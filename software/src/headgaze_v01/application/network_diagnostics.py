"""Headless network check for model-download failures.

Some computers fail every model download while the rest of the network works.
This module probes a few fixed HTTPS endpoints and reduces the outcomes to one
diagnosis code, so the UI can explain the likely cause. Core returns codes only;
the UI decides the wording.

Certificate checks stay on. The probes use the same SSL context and User-Agent
as the downloader, and they follow the system proxy the same way. Redirects are
not followed, so a probe never reaches a host other than the one it names.
Results are kept in memory on this computer and are not sent anywhere.
"""

from __future__ import annotations

import email.utils
import http.client
import logging
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable

from headgaze_v01.application.asset_download_service import (
    _USER_AGENT,
    _build_ssl_context,
)

logger = logging.getLogger(__name__)

NETWORK_FAIL = frozenset({"dns_error", "connect_error", "timeout", "proxy_error"})
GITHUB_KEYS = frozenset({"github", "github_objects"})
CLOCK_SKEW_LIMIT_S = 300.0


@dataclass(frozen=True)
class ProbeTarget:
    key: str  # "baidu", "google", "github", "github_objects", "huggingface", "pytorch", "meta"
    url: str
    group: str  # "basic" | "outside" | "download" | "mirror"


DEFAULT_TARGETS: tuple[ProbeTarget, ...] = (
    ProbeTarget("baidu", "https://www.baidu.com/", "basic"),
    ProbeTarget("google", "https://www.google.com/generate_204", "outside"),
    ProbeTarget("github", "https://github.com/", "download"),
    ProbeTarget("github_objects", "https://objects.githubusercontent.com/", "download"),
    ProbeTarget("huggingface", "https://huggingface.co/", "download"),
    ProbeTarget("pytorch", "https://download.pytorch.org/whl/", "download"),
    ProbeTarget("meta", "https://dl.fbaipublicfiles.com/", "download"),
    # "mirror" is an alternative model source. It is probed for information
    # only: its failures never change the diagnosis, except through rule 1.
    ProbeTarget("modelscope", "https://modelscope.cn/", "mirror"),
)


@dataclass(frozen=True)
class ProbeResult:
    key: str
    host: str  # hostname from the url
    group: str
    outcome: str  # "ok" | "dns_error" | "connect_error" | "timeout" | "certificate_error" | "tls_error" | "proxy_error"
    status: int | None  # HTTP status when a response arrived, else None
    elapsed_ms: int
    server_time: float | None  # epoch seconds parsed from the response "Date" header, else None
    local_time: float  # time.time() when the response/error arrived


@dataclass(frozen=True)
class NetworkDiagnosis:
    code: str  # see diagnose() for the rules
    results: tuple[ProbeResult, ...]
    proxy_detected: bool
    clock_skew_s: float | None  # server_time - local_time, from the first result that has server_time
    hosts: tuple[str, ...]  # hosts the conclusion is about; empty when not applicable


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Return 3xx responses as HTTPError instead of following them."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def classify_probe_error(error: BaseException) -> str:
    """Map a failed probe to an outcome code. Pure; never raises."""
    reason: BaseException | str | None = error
    if isinstance(error, urllib.error.URLError):
        inner = error.reason
        if isinstance(inner, BaseException):
            reason = inner
        else:
            if "timed out" in str(inner).lower():
                return "timeout"
            reason = None

    if isinstance(reason, ssl.SSLCertVerificationError):
        return "certificate_error"
    if isinstance(reason, ssl.SSLError):
        return "tls_error"
    if isinstance(reason, socket.gaierror):
        return "dns_error"
    if isinstance(reason, TimeoutError):  # socket.timeout is an alias in 3.10+
        return "timeout"
    if isinstance(reason, OSError) and "Tunnel connection failed" in str(reason):
        return "proxy_error"
    return "connect_error"


def _parse_date_header(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return email.utils.parsedate_to_datetime(value).timestamp()
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def _host_of(url: str) -> str:
    return urllib.parse.urlsplit(url).hostname or ""


def _fetch_one(target: ProbeTarget, timeout_sec: float) -> ProbeResult:
    """Send one HEAD request. Any HTTP response means DNS, TCP, TLS and HTTP worked."""
    started = time.monotonic()
    status: int | None = None
    server_time: float | None = None
    outcome = "ok"
    try:
        opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=_build_ssl_context()),
            _NoRedirect(),
        )
        request = urllib.request.Request(
            target.url,
            method="HEAD",
            headers={"User-Agent": _USER_AGENT},
        )
        with opener.open(request, timeout=timeout_sec) as response:
            status = int(response.status)
            server_time = _parse_date_header(response.headers.get("Date"))
    except urllib.error.HTTPError as error:
        status = int(error.code)
        server_time = _parse_date_header(
            error.headers.get("Date") if error.headers is not None else None
        )
    except Exception as error:  # never raise out of a probe
        outcome = classify_probe_error(error)
    local_time = time.time()
    return ProbeResult(
        key=target.key,
        host=_host_of(target.url),
        group=target.group,
        outcome=outcome,
        status=status,
        elapsed_ms=int((time.monotonic() - started) * 1000),
        server_time=server_time,
        local_time=local_time,
    )


def probe_targets(
    targets: tuple[ProbeTarget, ...] = DEFAULT_TARGETS,
    *,
    fetch: Callable[[ProbeTarget, float], ProbeResult] | None = None,
    timeout_sec: float = 5.0,
    deadline_sec: float = 8.0,
) -> tuple[ProbeResult, ...]:
    """Probe all targets in parallel and return results in target order.

    Each target runs in a daemon thread, so closing the app never waits for a
    slow probe. Targets still running at the deadline are reported as "timeout".
    """
    fetch_fn = fetch if fetch is not None else _fetch_one
    lock = threading.Lock()
    slots: list[ProbeResult | None] = [None] * len(targets)
    closed = False

    def _worker(index: int, target: ProbeTarget) -> None:
        try:
            result = fetch_fn(target, timeout_sec)
        except Exception as error:
            result = ProbeResult(
                key=target.key,
                host=_host_of(target.url),
                group=target.group,
                outcome=classify_probe_error(error),
                status=None,
                elapsed_ms=0,
                server_time=None,
                local_time=time.time(),
            )
        with lock:
            if not closed:
                slots[index] = result

    threads = [
        threading.Thread(
            target=_worker,
            args=(index, target),
            name=f"network-probe-{target.key}",
            daemon=True,
        )
        for index, target in enumerate(targets)
    ]
    for thread in threads:
        thread.start()

    deadline = time.monotonic() + deadline_sec
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))

    with lock:
        closed = True
        snapshot = list(slots)

    final: list[ProbeResult] = []
    for target, result in zip(targets, snapshot):
        if result is None:
            result = ProbeResult(
                key=target.key,
                host=_host_of(target.url),
                group=target.group,
                outcome="timeout",
                status=None,
                elapsed_ms=int(deadline_sec * 1000),
                server_time=None,
                local_time=time.time(),
            )
        final.append(result)
    return tuple(final)


def detect_proxy() -> bool:
    """True when the system has an HTTP or HTTPS proxy. The address is never returned."""
    proxies = urllib.request.getproxies()
    return any(str(proxies.get(scheme, "") or "").strip() for scheme in ("https", "http"))


def _unique_hosts(results: tuple[ProbeResult, ...]) -> tuple[str, ...]:
    seen: list[str] = []
    for result in results:
        if result.host not in seen:
            seen.append(result.host)
    return tuple(seen)


def diagnose(results: tuple[ProbeResult, ...], *, proxy_detected: bool) -> NetworkDiagnosis:
    """Reduce probe results to one diagnosis code. Pure.

    Rules, first match wins. "mirror" results take part only in rule 1:
      1. offline: every result (mirror included) is a network failure.
      2. clock_wrong: a certificate error and the clock differs from the server by over 300 s.
      3. proxy_inspection / certificate_general: every result is a certificate or TLS error.
         proxy_inspection when a proxy is configured, otherwise certificate_general.
      4. github_certificate / certificate_general: some certificate errors.
         github_certificate only when every failing certificate host is a GitHub host.
      5. outside_blocked: the basic probe works but every outside and download probe fails.
      6. rate_limited: some host answered HTTP 429.
      7. host_unreachable: some probes failed; lists those hosts.
      8. all_ok.
    """
    results = tuple(results)
    clock_skew_s: float | None = None
    for result in results:
        if result.server_time is not None:
            clock_skew_s = result.server_time - result.local_time
            break

    # Rule 1 (no results at all also counts as offline: nothing was reached)
    if all(r.outcome in NETWORK_FAIL for r in results):
        return NetworkDiagnosis("offline", results, proxy_detected, clock_skew_s, ())

    # Mirror probes do not affect the remaining rules.
    scored = tuple(r for r in results if r.group != "mirror")
    cert = tuple(r for r in scored if r.outcome == "certificate_error")

    # Rule 2
    if cert and clock_skew_s is not None and abs(clock_skew_s) > CLOCK_SKEW_LIMIT_S:
        return NetworkDiagnosis("clock_wrong", results, proxy_detected, clock_skew_s, ())

    # Rule 3
    if cert and all(r.outcome in {"certificate_error", "tls_error"} for r in scored):
        code = "proxy_inspection" if proxy_detected else "certificate_general"
        return NetworkDiagnosis(code, results, proxy_detected, clock_skew_s, ())

    # Rule 4
    if cert:
        code = (
            "github_certificate"
            if all(r.key in GITHUB_KEYS for r in cert)
            else "certificate_general"
        )
        return NetworkDiagnosis(
            code, results, proxy_detected, clock_skew_s, _unique_hosts(cert)
        )

    # Rule 5
    basic_ok = any(r.group == "basic" and r.outcome == "ok" for r in scored)
    outside_and_download = [r for r in scored if r.group in {"outside", "download"}]
    if basic_ok and all(r.outcome in NETWORK_FAIL for r in outside_and_download):
        return NetworkDiagnosis("outside_blocked", results, proxy_detected, clock_skew_s, ())

    # Rule 6
    limited = tuple(r for r in scored if r.status == 429)
    if limited:
        return NetworkDiagnosis(
            "rate_limited", results, proxy_detected, clock_skew_s, _unique_hosts(limited)
        )

    # Rule 7
    failing = tuple(r for r in scored if r.outcome != "ok")
    if failing:
        return NetworkDiagnosis(
            "host_unreachable", results, proxy_detected, clock_skew_s, _unique_hosts(failing)
        )

    # Rule 8
    return NetworkDiagnosis("all_ok", results, proxy_detected, clock_skew_s, ())


def run_network_check(
    *,
    targets: tuple[ProbeTarget, ...] = DEFAULT_TARGETS,
    fetch: Callable[[ProbeTarget, float], ProbeResult] | None = None,
) -> NetworkDiagnosis:
    """Probe the network and return a diagnosis. Logs one INFO line per check."""
    results = probe_targets(targets, fetch=fetch)
    diagnosis = diagnose(results, proxy_detected=detect_proxy())
    logger.info(
        "Network check: code=%s proxy=%s outcomes=%s",
        diagnosis.code,
        diagnosis.proxy_detected,
        ", ".join(f"{r.key}={r.outcome}" for r in diagnosis.results),
    )
    return diagnosis

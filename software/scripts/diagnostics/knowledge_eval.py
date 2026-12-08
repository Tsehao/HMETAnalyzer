"""Score the assistant's docs search against the test question set.

Reads ``software/assets/knowledge/eval/questions*.md`` (format in that file), searches
the docs index for every question whose answer is a document, and reports where the
first acceptable passage ranks, using the assistant's own retrieval
(``hmet_analyzer.agent.assistant.retrieve_docs``). Every question is also listed with the
route the assistant chose, so tool and action questions show whether routing is right.

Run through the dev environment, for example::

    scripts\\dev_env.bat run python scripts\\diagnostics\\knowledge_eval.py --out ..\\TMP\\tasks\\2026-12-07-knowledge-eval
    scripts\\dev_env.bat run python scripts\\diagnostics\\knowledge_eval.py --embed --out ...

``--embed`` starts the local embedding model (EmbeddingGemma 2) so the search is hybrid;
without it the search uses keywords only. The index is built in ``<out>/index``.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

SOFTWARE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SOFTWARE_ROOT / "src"))

from hmet_analyzer.agent.knowledge import (  # noqa: E402
    EMBEDDING_MODEL_KEY,
    KnowledgeService,
    default_doc_dir,
    default_knowledge_dir,
    default_notes_dir,
)

DEFAULT_QUESTIONS_DIR = SOFTWARE_ROOT / "assets" / "knowledge" / "eval"
DEFAULT_SERVER = SOFTWARE_ROOT / "tools" / "llama.cpp" / "llama-server.exe"
DEFAULT_EMBED_MODEL = SOFTWARE_ROOT / "assets" / "llm" / "models" / "embeddinggemma-2-Q8_0.gguf"
MISS_RANK = 99


@dataclass
class Question:
    qid: str
    text: str
    kind: str
    points: str
    locations: list[str]

    @property
    def doc_targets(self) -> list[tuple[str, str]]:
        """``(source part, title part)`` pairs; empty when the answer is a tool or action."""
        targets: list[tuple[str, str]] = []
        for location in self.locations:
            if location.startswith(("tool:", "action:")):
                continue
            source, _, title = location.partition("#")
            targets.append((source.strip(), title.strip()))
        return targets


@dataclass
class Result:
    qid: str
    text: str
    kind: str
    rank: int = MISS_RANK
    raw_rank: int = MISS_RANK
    method: str = ""
    top: list[str] = field(default_factory=list)
    route: str = ""


def parse_questions(path: Path) -> list[Question]:
    """Rows of the Markdown table whose first cell looks like ``Q01``."""
    questions: list[Question] = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 5 or not cells[0][:1] == "Q" or not cells[0][1:].isdigit():
            continue
        locations = [part.strip() for part in cells[4].split(";") if part.strip()]
        questions.append(Question(cells[0], cells[1], cells[2], cells[3], locations))
    return questions


def load_questions(paths: list[Path]) -> list[Question]:
    questions: list[Question] = []
    for path in paths:
        questions.extend(parse_questions(path))
    return questions


def _matches(chunk, targets: list[tuple[str, str]]) -> bool:
    return any(source in chunk.source_id and title in chunk.title for source, title in targets)


def _label(chunk) -> str:
    return f"{chunk.source_id} › {chunk.title}"


def _build_service(out: Path, embed: bool, server: Path, model: Path):
    manager = None
    if embed:
        from hmet_analyzer.agent.runtime import LocalModelManager

        manager = LocalModelManager(server_exe_provider=lambda: server, log_dir=out / "logs")
    service = KnowledgeService(
        index_dir=out / "index",
        doc_dir_provider=default_doc_dir,
        notes_dir=default_notes_dir(),
        knowledge_dir=default_knowledge_dir(),
        embed_model_provider=(lambda: model) if embed else (lambda: None),
        cap_provider=lambda: 2304,
        manager=manager,
        embed_model_id_provider=lambda: EMBEDDING_MODEL_KEY,
    )
    return service, manager


def evaluate(service, questions: list[Question], top_k: int) -> list[Result]:
    """``rank`` comes from the assistant's retrieval (route boosts, language preference, one
    language per section), so it matches what the model is given; ``raw_rank`` is the plain
    index search, for comparison."""
    from hmet_analyzer.agent.assistant import Route, classify_question, detect_language, retrieve_docs

    results: list[Result] = []
    for question in questions:
        result = Result(question.qid, question.text, question.kind)
        route = classify_question(question.text)
        result.route = route.value
        targets = question.doc_targets
        if targets:
            docs_route = route if route in (Route.SOFTWARE, Route.ERROR, Route.CONCEPT) else Route.SOFTWARE
            sources, method = retrieve_docs(
                service,
                question.text,
                docs_route,
                language=detect_language(question.text),
                budget_tokens=10**6,
                max_sources=20,
            )
            result.method = method or "none"
            result.top = [f"{s.source_id} › {s.title}" for s in sources[:top_k]]
            for source in sources:
                if any(src in source.source_id and title in source.title for src, title in targets):
                    result.rank = source.number
                    break
            raw = service.search_detailed(question.text, top_k=20)
            for position, hit in enumerate(raw.hits, start=1):
                if _matches(hit.chunk, targets):
                    result.raw_rank = position
                    break
        results.append(result)
    return results


def summarise(results: list[Result]) -> dict[str, float]:
    ranked = [r for r in results if r.method]
    if not ranked:
        return {"questions": 0}
    count = len(ranked)
    return {
        "questions": count,
        "top1": sum(r.rank == 1 for r in ranked) / count,
        "top3": sum(r.rank <= 3 for r in ranked) / count,
        "mrr": sum(1.0 / r.rank for r in ranked) / count,
        "raw_top3": sum(r.raw_rank <= 3 for r in ranked) / count,
        "raw_mrr": sum(1.0 / r.raw_rank for r in ranked) / count,
    }


def write_report(out: Path, results: list[Result], summary: dict[str, float]) -> Path:
    lines = ["# Docs search evaluation", ""]
    if summary.get("questions"):
        lines.append(
            f"Doc questions: {summary['questions']}; top-1 {summary['top1']:.0%}, "
            f"top-3 {summary['top3']:.0%}, MRR {summary['mrr']:.3f} "
            f"(plain index search: top-3 {summary['raw_top3']:.0%}, MRR {summary['raw_mrr']:.3f})"
        )
    lines += ["", "| ID | Question | Type | Rank | Plain rank | Method | Route | First hit |", "|---|---|---|---|---|---|---|---|"]
    for r in results:
        rank = "-" if not r.method else ("miss" if r.rank == MISS_RANK else str(r.rank))
        raw = "-" if not r.method else ("miss" if r.raw_rank == MISS_RANK else str(r.raw_rank))
        first = r.top[0] if r.top else ""
        lines.append(f"| {r.qid} | {r.text} | {r.kind} | {rank} | {raw} | {r.method or '-'} | {r.route or '-'} | {first} |")
    misses = [r for r in results if r.method and r.rank > 3]
    if misses:
        lines += ["", "## Not in the top 3", ""]
        for r in misses:
            lines.append(f"- {r.qid} {r.text}")
            lines += [f"  - {label}" for label in r.top]
    path = out / "report.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "results.json").write_text(
        json.dumps({"summary": summary, "results": [asdict(r) for r in results]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--questions", type=Path, nargs="*", help="question files (default: eval/questions*.md)")
    parser.add_argument("--out", type=Path, default=None, help="output folder (index, report.md, results.json)")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--embed", action="store_true", help="start the embedding model for hybrid search")
    parser.add_argument("--server", type=Path, default=DEFAULT_SERVER)
    parser.add_argument("--embed-model", type=Path, default=DEFAULT_EMBED_MODEL)
    args = parser.parse_args(argv)

    out = args.out or SOFTWARE_ROOT.parent / "TMP" / "tasks" / f"{date.today().isoformat()}-knowledge-eval"
    out.mkdir(parents=True, exist_ok=True)
    paths = args.questions or sorted(DEFAULT_QUESTIONS_DIR.glob("questions*.md"))
    questions = load_questions(list(paths))
    if not questions:
        print("No questions found.", file=sys.stderr)
        return 2

    service, manager = _build_service(out, args.embed, args.server, args.embed_model)
    try:
        method = service.ensure_index()
        results = evaluate(service, questions, args.top_k)
    finally:
        if manager is not None:
            manager.shutdown()
    summary = summarise(results)
    report = write_report(out, results, summary)
    sys.stdout.reconfigure(encoding="utf-8")
    print(f"index: {method}; report: {report}")
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

import QtQuick
import Theme

// Welcome hero: fanned eye trackers above a minimalist live telemetry grid.
// All content is decorative; Canvas telemetry paints only while visible.
Item {
    id: root

    Accessible.ignored: true

    property url assetsUrl
    property bool active: false
    property real time: 1.0

    readonly property bool animating: visible && active
        && Qt.application.state === Qt.ApplicationActive
        && !Theme.reduceMotion

    readonly property real _sceneX: 46
    readonly property real _sceneY: 404
    readonly property real _fanCenterX: 345
    readonly property real _fanCenterY: 246
    readonly property real _saccade: 0.17

    property var _trail: []
    property int _seed: 11
    property int _lastAoi: 0
    property double _lastTick: 0

    implicitWidth: 690
    implicitHeight: 730

    function _asset(name) { return String(assetsUrl) + "/" + name }
    function _clamp(v) { return Math.max(0, Math.min(1, v)) }
    function _ease(v) { return v * v * (3 - 2 * v) }

    function _random() {
        _seed = (_seed * 16807) % 2147483647
        return _seed / 2147483647
    }

    function _pick(start) {
        let aoi = Math.floor(_random() * 3)
        if (aoi === _lastAoi)
            aoi = (aoi + 1) % 3
        _lastAoi = aoi
        return {
            a: aoi, u: 0.28 + _random() * 0.44, v: 0.28 + _random() * 0.44,
            d: 0.65 + _random() * 0.7, start: start, bend: (_random() - 0.5) * 34
        }
    }

    function _advance(t) {
        if (_trail.length === 0 || t < _trail[0].start) {
            _seed = 11
            _lastAoi = 0
            _trail = [_pick(t)]
        }
        let last = _trail[_trail.length - 1]
        while (t >= last.start + last.d) {
            last = _pick(last.start + last.d + _saccade)
            _trail.push(last)
            if (_trail.length > 3)
                _trail.shift()
        }
    }

    function _aois(t) {
        return [
            { n: "Building", x: 22, y: 48, w: 124, h: 70 },
            { n: "Vehicle", x: 194 + Math.sin(t * 0.5) * 3, y: 122, w: 72, h: 60 },
            { n: "Sign", x: 286, y: 48, w: 72, h: 70 }
        ]
    }

    function _point(f, boxes) {
        const b = boxes[f.a]
        return { x: b.x + f.u * b.w, y: b.y + f.v * b.h }
    }

    function _gaze(t, boxes) {
        const last = _trail[_trail.length - 1]
        const prev = _trail.length > 1 ? _trail[_trail.length - 2] : null
        const end = _point(last, boxes)
        let p = end
        if (prev && t < last.start) {
            const s = _point(prev, boxes)
            const m = _ease(_clamp(1 - (last.start - t) / _saccade))
            const cx = (s.x + end.x) / 2 + last.bend
            const cy = (s.y + end.y) / 2 - last.bend * 0.5
            p = {
                x: (1 - m) * (1 - m) * s.x + 2 * m * (1 - m) * cx + m * m * end.x,
                y: (1 - m) * (1 - m) * s.y + 2 * m * (1 - m) * cy + m * m * end.y
            }
        }
        return {
            x: p.x + Math.sin(t * 19) * 0.5,
            y: p.y + Math.cos(t * 23) * 0.45,
            active: t >= last.start ? last.a : -1
        }
    }

    function _rounded(ctx, x, y, w, h, r) {
        ctx.beginPath()
        ctx.moveTo(x + r, y)
        ctx.arcTo(x + w, y, x + w, y + h, r)
        ctx.arcTo(x + w, y + h, x, y + h, r)
        ctx.arcTo(x, y + h, x, y, r)
        ctx.arcTo(x, y, x + w, y, r)
        ctx.closePath()
    }

    function _font(weight, size) {
        return weight + " " + size + "px '" + Theme.fontFamily + "'"
    }

    function _badge(ctx, x, y, label, dotColor, iconType) {
        ctx.font = _font(600, 9.5)
        const textW = ctx.measureText(label).width
        const textOffset = iconType === "glasses" ? 22 : (iconType === "pin" ? 18 : 16.5)
        const w = Math.ceil(textOffset + textW + 8)
        const h = 18
        _rounded(ctx, x, y, w, h, 9)
        ctx.fillStyle = "rgba(255,255,255,0.92)"
        ctx.fill()
        ctx.strokeStyle = "#E2E8F0"
        ctx.lineWidth = 1
        ctx.stroke()

        if (iconType === "glasses") {
            ctx.strokeStyle = "#475569"
            ctx.lineWidth = 1.15
            ctx.beginPath()
            ctx.rect(x + 7, y + 7, 4.5, 4)
            ctx.rect(x + 13.5, y + 7, 4.5, 4)
            ctx.moveTo(x + 11.5, y + 8.5)
            ctx.lineTo(x + 13.5, y + 8.5)
            ctx.stroke()
        } else if (iconType === "pin") {
            ctx.fillStyle = "#1F2937"
            ctx.beginPath()
            ctx.arc(x + 10.5, y + 7.8, 2.8, 0, Math.PI * 2)
            ctx.fill()
            ctx.beginPath()
            ctx.moveTo(x + 8.3, y + 9.5)
            ctx.lineTo(x + 10.5, y + 13.4)
            ctx.lineTo(x + 12.7, y + 9.5)
            ctx.closePath()
            ctx.fill()
            ctx.fillStyle = "#FFFFFF"
            ctx.beginPath()
            ctx.arc(x + 10.5, y + 7.8, 1.0, 0, Math.PI * 2)
            ctx.fill()
        } else {
            ctx.fillStyle = dotColor
            ctx.beginPath()
            ctx.arc(x + 9.5, y + 9, 2.6, 0, Math.PI * 2)
            ctx.fill()
        }
        ctx.fillStyle = "#334155"
        ctx.textBaseline = "middle"
        ctx.fillText(label, x + textOffset, y + 9.5)
    }

    function _paintStreetScene(ctx, t, w, h) {
        // Minimalist architectural light-studio road scene
        ctx.fillStyle = "#FAFBFD"
        ctx.fillRect(0, 0, w, 118)
        ctx.fillStyle = "#F3F6FA"
        ctx.fillRect(0, 118, w, h - 118)

        ctx.strokeStyle = "#E2E8F0"
        ctx.lineWidth = 1
        ctx.beginPath()
        ctx.moveTo(0, 118)
        ctx.lineTo(w, 118)
        ctx.stroke()

        // Road trapezoid
        ctx.fillStyle = "#E9EFF6"
        ctx.beginPath()
        ctx.moveTo(180, 118)
        ctx.lineTo(260, 118)
        ctx.lineTo(364, h)
        ctx.lineTo(88, h)
        ctx.closePath()
        ctx.fill()

        ctx.strokeStyle = "#CBD5E1"
        ctx.lineWidth = 1.1
        ctx.beginPath()
        ctx.moveTo(180, 118)
        ctx.lineTo(88, h)
        ctx.moveTo(260, 118)
        ctx.lineTo(364, h)
        ctx.stroke()

        // Subtle animated center lane dashes
        const phase = (t * 28) % 24
        ctx.strokeStyle = "#FFFFFF"
        for (let d = -24 + phase; d < 120; d += 24) {
            const p0 = Math.max(0, d / 114)
            const p1 = Math.min(1, (d + 11) / 114)
            if (p1 <= p0) continue
            const y0 = 118 + p0 * (h - 118)
            const y1 = 118 + p1 * (h - 118)
            const x0 = 220 + (y0 - 118) * 0.055
            const x1 = 220 + (y1 - 118) * 0.055
            ctx.lineWidth = 1.2 + p0 * 1.4
            ctx.beginPath()
            ctx.moveTo(x0, y0)
            ctx.lineTo(x1, y1)
            ctx.stroke()
        }

        // Left minimalist building blocks
        const blds = [
            { x: 26, y: 66, w: 34, h: 52 },
            { x: 64, y: 52, w: 40, h: 66 },
            { x: 108, y: 74, w: 34, h: 44 }
        ]
        for (const b of blds) {
            ctx.fillStyle = "#EFF3F8"
            ctx.fillRect(b.x, b.y, b.w, b.h)
            ctx.strokeStyle = "#CBD5E1"
            ctx.lineWidth = 1
            ctx.strokeRect(b.x, b.y, b.w, b.h)
            ctx.strokeStyle = "rgba(148,163,184,0.32)"
            ctx.lineWidth = 0.8
            for (let wy = b.y + 8; wy < b.y + b.h - 6; wy += 9) {
                ctx.beginPath()
                ctx.moveTo(b.x + 6, wy)
                ctx.lineTo(b.x + b.w - 6, wy)
                ctx.stroke()
            }
        }

        // Right minimalist traffic sign
        ctx.strokeStyle = "#94A3B8"
        ctx.lineWidth = 1.5
        ctx.beginPath()
        ctx.moveTo(322, 92)
        ctx.lineTo(322, 118)
        ctx.stroke()

        _rounded(ctx, 304, 58, 36, 34, 6)
        ctx.fillStyle = "#FFFFFF"
        ctx.fill()
        ctx.strokeStyle = "#94A3B8"
        ctx.lineWidth = 1.2
        ctx.stroke()

        ctx.strokeStyle = "#64748B"
        ctx.lineWidth = 1.4
        ctx.beginPath()
        ctx.moveTo(322, 82)
        ctx.lineTo(322, 69)
        ctx.moveTo(317.5, 73.5)
        ctx.lineTo(322, 69)
        ctx.lineTo(326.5, 73.5)
        ctx.stroke()

        // Center minimalist vehicle silhouette
        const vx = 202 + Math.sin(t * 0.5) * 3
        const vy = 132

        ctx.fillStyle = "rgba(15,23,42,0.08)"
        ctx.beginPath()
        ctx.ellipse(vx + 28, vy + 43, 28, 4.5, 0, 0, Math.PI * 2)
        ctx.fill()

        ctx.fillStyle = "#475569"
        _rounded(ctx, vx + 4, vy + 33, 8, 9, 2)
        ctx.fill()
        _rounded(ctx, vx + 44, vy + 33, 8, 9, 2)
        ctx.fill()

        _rounded(ctx, vx, vy + 14, 56, 23, 5)
        ctx.fillStyle = "#FFFFFF"
        ctx.fill()
        ctx.strokeStyle = "#94A3B8"
        ctx.lineWidth = 1.2
        ctx.stroke()

        ctx.beginPath()
        ctx.moveTo(vx + 9, vy + 15)
        ctx.lineTo(vx + 16, vy + 2)
        ctx.lineTo(vx + 40, vy + 2)
        ctx.lineTo(vx + 47, vy + 15)
        ctx.closePath()
        ctx.fillStyle = "#E9EFF6"
        ctx.fill()
        ctx.strokeStyle = "#94A3B8"
        ctx.lineWidth = 1.1
        ctx.stroke()

        _rounded(ctx, vx + 6, vy + 21, 10, 3.5, 1.5)
        ctx.fillStyle = "#CBD5E1"
        ctx.fill()
        _rounded(ctx, vx + 40, vy + 21, 10, 3.5, 1.5)
        ctx.fill()
        _rounded(ctx, vx + 22, vy + 26, 12, 5, 1.5)
        ctx.fillStyle = "#E2E8F0"
        ctx.fill()
    }

    function _brackets(ctx, a, on) {
        ctx.globalAlpha = on ? 1 : 0.45
        if (on) {
            _rounded(ctx, a.x, a.y, a.w, a.h, 6)
            ctx.fillStyle = "rgba(31,41,55,0.06)"
            ctx.fill()
        }
        ctx.strokeStyle = on ? "#1F2937" : "#94A3B8"
        ctx.lineWidth = on ? 1.5 : 1.0
        const L = on ? 10 : 7
        const corners = [[a.x, a.y, 1, 1], [a.x + a.w, a.y, -1, 1], [a.x, a.y + a.h, 1, -1], [a.x + a.w, a.y + a.h, -1, -1]]
        for (const c of corners) {
            ctx.beginPath()
            ctx.moveTo(c[0] + c[2] * L, c[1])
            ctx.lineTo(c[0], c[1])
            ctx.lineTo(c[0], c[1] + c[3] * L)
            ctx.stroke()
        }
        ctx.globalAlpha = 1
        if (on) {
            ctx.font = _font(600, 9.5)
            const w = Math.ceil(ctx.measureText(a.n).width + 14)
            const y = Math.max(a.y - 19, 28)
            _rounded(ctx, a.x, y, w, 16, 8)
            ctx.fillStyle = "#FFFFFF"
            ctx.fill()
            ctx.strokeStyle = "#CBD2DA"
            ctx.lineWidth = 1
            ctx.stroke()
            ctx.fillStyle = "#111827"
            ctx.textBaseline = "middle"
            ctx.fillText(a.n, a.x + 7, y + 8.5)
        }
    }

    function _dot(ctx, x, y, r) {
        const glow = ctx.createRadialGradient(x, y, 0, x, y, r * 3.4)
        glow.addColorStop(0, "rgba(31,41,55,0.34)")
        glow.addColorStop(1, "rgba(31,41,55,0)")
        ctx.fillStyle = glow
        ctx.beginPath()
        ctx.arc(x, y, r * 3.4, 0, Math.PI * 2)
        ctx.fill()

        ctx.beginPath()
        ctx.arc(x, y, r, 0, Math.PI * 2)
        ctx.fillStyle = "#1F2937"
        ctx.fill()
        ctx.strokeStyle = "#FFFFFF"
        ctx.lineWidth = 1.6
        ctx.stroke()
    }

    function _paintMain(ctx, t, boxes, g) {
        ctx.save()
        _rounded(ctx, 15, 9, 370, 230, 11)
        ctx.clip()
        ctx.translate(14, 8)

        _paintStreetScene(ctx, t, 372, 232)

        for (let i = 0; i < boxes.length; i++)
            _brackets(ctx, boxes[i], i === g.active)

        for (let i = 1; i < _trail.length; i++) {
            if (t < _trail[i].start - _saccade)
                continue
            const s = _point(_trail[i - 1], boxes)
            const e = _point(_trail[i], boxes)
            ctx.strokeStyle = "rgba(31,41,55," + (i === _trail.length - 1 ? 0.55 : 0.22) + ")"
            ctx.lineWidth = 1.25
            ctx.beginPath()
            ctx.moveTo(s.x, s.y)
            ctx.quadraticCurveTo((s.x + e.x) / 2 + _trail[i].bend, (s.y + e.y) / 2 - _trail[i].bend * 0.5, e.x, e.y)
            ctx.stroke()
        }

        _dot(ctx, g.x, g.y, 4.4)
        _badge(ctx, 10, 8, "HMET · SCENE", "#1F2937", "glasses")
        ctx.restore()
    }

    function _paintGps(ctx, t) {
        ctx.save()
        _rounded(ctx, 401, 9, 204, 162, 11)
        ctx.clip()
        ctx.translate(400, 8)

        ctx.fillStyle = "#FAFBFD"
        ctx.fillRect(0, 0, 206, 164)

        // Minimalist cartographic grid and faint blocks
        ctx.strokeStyle = "#EFF3F8"
        ctx.lineWidth = 1
        for (let gx = 22; gx < 206; gx += 24) {
            ctx.beginPath()
            ctx.moveTo(gx, 0)
            ctx.lineTo(gx, 164)
            ctx.stroke()
        }
        for (let gy = 22; gy < 164; gy += 24) {
            ctx.beginPath()
            ctx.moveTo(0, gy)
            ctx.lineTo(206, gy)
            ctx.stroke()
        }
        ctx.fillStyle = "#F1F5F9"
        _rounded(ctx, 26, 48, 34, 28, 4)
        ctx.fill()
        _rounded(ctx, 146, 56, 36, 32, 4)
        ctx.fill()
        _rounded(ctx, 64, 118, 42, 24, 4)
        ctx.fill()

        const cx = 103
        const cy = 94
        const route = a => ({
            x: cx + (52 + 12 * Math.sin(3 * a)) * Math.cos(a),
            y: cy + (38 + 8 * Math.cos(2 * a)) * Math.sin(a)
        })
        const th = t * 0.45

        ctx.lineCap = "round"
        ctx.strokeStyle = "#CBD5E1"
        ctx.lineWidth = 1.6
        ctx.beginPath()
        for (let i = 0; i <= 60; i++) {
            const p = route(i / 60 * Math.PI * 2)
            if (i === 0) ctx.moveTo(p.x, p.y); else ctx.lineTo(p.x, p.y)
        }
        ctx.closePath()
        ctx.stroke()

        for (const pass of [[5.5, "rgba(31,41,55,0.16)"], [2.2, "#1F2937"]]) {
            ctx.lineWidth = pass[0]
            ctx.strokeStyle = pass[1]
            ctx.beginPath()
            for (let i = 0; i <= 30; i++) {
                const p = route(th - 1.9 + i * 1.9 / 30)
                if (i === 0) ctx.moveTo(p.x, p.y); else ctx.lineTo(p.x, p.y)
            }
            ctx.stroke()
        }
        ctx.lineCap = "butt"

        const p = route(th)
        const pulse = (t * 0.7) % 1
        ctx.beginPath()
        ctx.arc(p.x, p.y, 4.5 + 12 * pulse, 0, Math.PI * 2)
        ctx.strokeStyle = "rgba(31,41,55," + (0.45 * (1 - pulse)) + ")"
        ctx.lineWidth = 1.3
        ctx.stroke()

        ctx.beginPath()
        ctx.arc(p.x, p.y, 4.3, 0, Math.PI * 2)
        ctx.fillStyle = "#1F2937"
        ctx.fill()
        ctx.strokeStyle = "#FFFFFF"
        ctx.lineWidth = 1.8
        ctx.stroke()

        _badge(ctx, 10, 10, "GPS", "#1F2937", "pin")

        ctx.font = _font(700, 9)
        ctx.fillStyle = "#94A3B8"
        ctx.textAlign = "right"
        ctx.textBaseline = "middle"
        ctx.fillText("N", 184, 19.5)
        ctx.textAlign = "start"
        ctx.strokeStyle = "#94A3B8"
        ctx.lineWidth = 1.2
        ctx.beginPath()
        ctx.moveTo(190, 22.5)
        ctx.lineTo(190, 15.5)
        ctx.moveTo(187.5, 18)
        ctx.lineTo(190, 15.5)
        ctx.lineTo(192.5, 18)
        ctx.stroke()

        ctx.restore()
    }

    function _paintExternal(ctx, t, g) {
        const k = 206 / 300
        ctx.save()
        _rounded(ctx, 401, 185, 204, 126, 11)
        ctx.clip()
        ctx.translate(400, 184)

        ctx.save()
        ctx.scale(k, k)
        ctx.translate(-38, -30)
        _paintStreetScene(ctx, t + 0.04, 372, 232)
        ctx.restore()

        _dot(ctx, (g.x - 38) * k, (g.y - 30) * k, 3.4)

        const pulseDot = (t % 1.2) < 0.72 ? "#1F2937" : "rgba(31,41,55,0.35)"
        _badge(ctx, 10, 10, "CAM 2", pulseDot, "dot")
        ctx.restore()
    }

    function _wave(u) {
        return Math.sin(u * 0.08) * 4.2 + Math.sin(u * 0.21) * 1.9
    }

    function _paintSync(ctx, t) {
        const s = (t % 9) / 9
        const off = s < 0.3 ? 42 * (1 - _ease(s / 0.3)) : (s > 0.94 ? 42 * _ease((s - 0.94) / 0.06) : 0)
        const locked = off < 0.5

        ctx.save()
        _rounded(ctx, 15, 253, 370, 58, 11)
        ctx.clip()
        ctx.translate(14, 252)

        ctx.font = _font(700, 9.5)
        ctx.fillStyle = "#64748B"
        ctx.textBaseline = "middle"
        ctx.fillText("SYNC", 16, 30.5)

        const statusText = locked ? "Synced" : "Aligning"
        ctx.font = _font(600, 10)
        const pillW = Math.max(72, Math.ceil(ctx.measureText(statusText).width + 28))
        const pillX = 372 - 14 - pillW
        const pillY = 18
        const pillH = 24
        const waveEnd = pillX - 14

        const secondStroke = locked ? "#6B7280" : "#94A3B8"
        const lines = [
            [21, "#1F2937", "rgba(31,41,55,0.12)", 0],
            [39, secondStroke, "rgba(148,163,184,0.12)", off]
        ]
        for (const line of lines) {
            for (const pass of [[3.8, line[2]], [1.4, line[1]]]) {
                ctx.lineWidth = pass[0]
                ctx.strokeStyle = pass[1]
                ctx.beginPath()
                for (let x = 58; x <= waveEnd; x += 3) {
                    const y = line[0] + _wave(x + t * 28 + line[3])
                    if (x === 58) ctx.moveTo(x, y); else ctx.lineTo(x, y)
                }
                ctx.stroke()
            }
        }

        _rounded(ctx, pillX, pillY, pillW, pillH, 12)
        ctx.fillStyle = locked ? "#F0FDF4" : "#F8FAFC"
        ctx.fill()
        ctx.strokeStyle = locked ? "#BBF7D0" : "#E2E8F0"
        ctx.lineWidth = 1
        ctx.stroke()

        ctx.fillStyle = locked ? "#16A34A" : "#1F2937"
        ctx.beginPath()
        ctx.arc(pillX + 12, pillY + 12, 3, 0, Math.PI * 2)
        ctx.fill()

        ctx.font = _font(600, 10)
        ctx.fillStyle = locked ? "#15803D" : "#475569"
        ctx.textBaseline = "middle"
        ctx.fillText(statusText, pillX + 20, pillY + 12.5)

        ctx.restore()
    }

    function _paintOverlay(ctx) {
        const t = time
        _advance(t)
        ctx.reset()
        const boxes = _aois(t)
        const g = _gaze(t, boxes)
        _paintMain(ctx, t, boxes, g)
        _paintGps(ctx, t)
        _paintExternal(ctx, t, g)
        _paintSync(ctx, t)
    }

    onAnimatingChanged: _lastTick = Date.now()
    onTimeChanged: if (overlay.available) overlay.requestPaint()

    Timer {
        interval: 33
        repeat: true
        running: root.animating
        onTriggered: {
            const now = Date.now()
            root.time += Math.min(0.1, (now - root._lastTick) / 1000)
            root._lastTick = now
        }
    }

    component FanGlasses: Image {
        required property string file
        required property real shownWidth
        required property real offsetX
        required property real offsetY
        required property real phase

        // Baked with a 100 px transparent margin around a 760 px product image.
        readonly property real _ratio: 960 / 760
        width: shownWidth * _ratio
        height: width * (sourceSize.width > 0 ? sourceSize.height / sourceSize.width : 0.5)
        x: root._fanCenterX + offsetX - width / 2
        y: root._fanCenterY + offsetY - height / 2 - 2.5 * (1 + Math.sin(root.time * Math.PI / 3 + phase))
        source: root._asset(file)
        fillMode: Image.PreserveAspectFit
        smooth: true
        mipmap: true
        asynchronous: true
    }

    FanGlasses { file: "glasses_adhawk.png"; shownWidth: 276; offsetX: -196; offsetY: 34; phase: 0; rotation: -17; z: 1 }
    FanGlasses { file: "glasses_hmet.png"; shownWidth: 306; offsetX: 190; offsetY: 30; phase: 4.2; rotation: 17; z: 2 }
    FanGlasses { file: "glasses_ais.png"; shownWidth: 318; offsetX: 0; offsetY: -112; phase: 2.1; z: 3 }

    Item {
        x: root._sceneX
        y: root._sceneY
        width: 620
        height: 320

        // 4 light surface cards matching WelcomePage styling
        Rectangle {
            x: 14; y: 8; width: 372; height: 232
            radius: Theme.rLg
            color: Theme.bgSurface
            border.color: Theme.borderDefault
            border.width: 1
        }
        Rectangle {
            x: 400; y: 8; width: 206; height: 164
            radius: Theme.rLg
            color: Theme.bgSurface
            border.color: Theme.borderDefault
            border.width: 1
        }
        Rectangle {
            x: 14; y: 252; width: 372; height: 60
            radius: Theme.rLg
            color: Theme.bgSurface
            border.color: Theme.borderDefault
            border.width: 1
        }
        Rectangle {
            x: 400; y: 184; width: 206; height: 128
            radius: Theme.rLg
            color: Theme.bgSurface
            border.color: Theme.borderDefault
            border.width: 1
        }

        Canvas {
            id: overlay
            anchors.fill: parent
            antialiasing: true
            onPaint: root._paintOverlay(getContext("2d"))
            onAvailableChanged: if (available) requestPaint()
        }
    }
}

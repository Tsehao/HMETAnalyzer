import QtQuick
import QtQuick.Shapes
import Theme

// Run-state loop (checklist 3.2, reference 1): a thin ring with a spinning arc while `done`
// is false. Setting `done` contracts the ring into a filled disc (ringColor -> doneColor)
// and then draws the check stroke in. Clearing `done` resets the look at once.
// The spin only runs while the item is shown, the window is not minimised and reduceMotion
// is off. With reduceMotion the final look is set immediately and the loading arc stays still.
Item {
    id: root

    property color ringColor: Theme.primary
    property color doneColor: Theme.success
    property color checkColor: Theme.textOnPrimary
    property real lineWidth: 2
    property bool done: false

    readonly property bool _alive: visible && (Window.window ? Window.window.visibility !== Window.Minimized : true)
    readonly property bool _spinning: _alive && !done && !Theme.reduceMotion
    readonly property real _cx: width / 2
    readonly property real _cy: height / 2
    readonly property real _r: Math.min(width, height) / 2
    readonly property real _lw: Math.min(lineWidth, _r)

    // 0 = open ring, 1 = filled disc. Written by the animation below, never bound.
    property real _disc: 0
    // 0..1 check draw-on. Written by the animation below, never bound.
    property real _check: 0
    // Length of the loading arc in degrees; breathes while spinning.
    property real _sweep: 110

    implicitWidth: 16
    implicitHeight: 16

    function _mix(a, b, t) {
        return Qt.rgba(a.r + (b.r - a.r) * t, a.g + (b.g - a.g) * t, a.b + (b.b - a.b) * t, a.a + (b.a - a.a) * t)
    }

    function _sync(animate) {
        morphAnim.stop()
        if (done && animate && !Theme.reduceMotion) {
            morphAnim.start()
        } else {
            _disc = done ? 1 : 0
            _check = done ? 1 : 0
        }
    }

    onDoneChanged: _sync(true)
    Component.onCompleted: _sync(false)

    // Contract (ring -> disc), then the check draws on.
    SequentialAnimation {
        id: morphAnim
        NumberAnimation {
            target: root; property: "_disc"; from: 0; to: 1
            duration: Theme.motion.base
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
        }
        NumberAnimation {
            target: root; property: "_check"; from: 0; to: 1
            duration: Theme.motion.emphasis
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.emphasized
        }
    }

    // Faint full track behind the loading arc.
    Shape {
        anchors.fill: parent
        preferredRendererType: Shape.CurveRenderer
        opacity: 0.22 * (1 - root._disc)
        visible: opacity > 0
        ShapePath {
            strokeColor: root.ringColor
            strokeWidth: root._lw
            fillColor: "transparent"
            PathAngleArc {
                centerX: root._cx; centerY: root._cy
                radiusX: root._r - root._lw / 2; radiusY: root._r - root._lw / 2
                startAngle: 0; sweepAngle: 360
            }
        }
    }

    // Loading arc: spins and breathes. Static at a fixed length under reduceMotion.
    Shape {
        id: arc
        anchors.fill: parent
        preferredRendererType: Shape.CurveRenderer
        opacity: 1 - root._disc
        visible: opacity > 0
        ShapePath {
            strokeColor: root.ringColor
            strokeWidth: root._lw
            fillColor: "transparent"
            capStyle: ShapePath.RoundCap
            PathAngleArc {
                centerX: root._cx; centerY: root._cy
                radiusX: root._r - root._lw / 2; radiusY: root._r - root._lw / 2
                startAngle: -90; sweepAngle: root._sweep
            }
        }
        NumberAnimation on rotation {
            from: 0; to: 360
            duration: Theme.motion.loopShimmer
            loops: Animation.Infinite
            running: root._spinning && arc.visible
        }
    }

    SequentialAnimation on _sweep {
        loops: Animation.Infinite
        running: root._spinning && arc.visible
        NumberAnimation {
            to: 250; duration: Theme.motion.loopPulse / 2
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
        NumberAnimation {
            to: 110; duration: Theme.motion.loopPulse / 2
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
    }

    // Ring -> disc: one stroke whose inner edge closes while its outer edge stays put.
    Shape {
        anchors.fill: parent
        preferredRendererType: Shape.CurveRenderer
        visible: root._disc > 0
        ShapePath {
            strokeColor: root._mix(root.ringColor, root.doneColor, root._disc)
            strokeWidth: root._r - (root._r - root._lw) * (1 - root._disc)
            fillColor: "transparent"
            PathAngleArc {
                centerX: root._cx; centerY: root._cy
                radiusX: (root._r + (root._r - root._lw) * (1 - root._disc)) / 2
                radiusY: radiusX
                startAngle: 0; sweepAngle: 360
            }
        }
    }

    // Check stroke: same two-segment draw-on as CheckMark, sized to the disc.
    readonly property point _a: Qt.point(_cx - 0.46 * _r, _cy + 0.04 * _r)
    readonly property point _b: Qt.point(_cx - 0.14 * _r, _cy + 0.36 * _r)
    readonly property point _c: Qt.point(_cx + 0.46 * _r, _cy - 0.30 * _r)
    readonly property real _l1: Math.hypot(_b.x - _a.x, _b.y - _a.y)
    readonly property real _l2: Math.hypot(_c.x - _b.x, _c.y - _b.y)
    readonly property real _t: Math.max(0, Math.min(1, root._check)) * (_l1 + _l2)
    readonly property var _pts: {
        if (_t <= _l1) {
            const f = _l1 > 0 ? _t / _l1 : 0
            return [_a, Qt.point(_a.x + (_b.x - _a.x) * f, _a.y + (_b.y - _a.y) * f)]
        }
        const g = _l2 > 0 ? (_t - _l1) / _l2 : 0
        return [_a, _b, Qt.point(_b.x + (_c.x - _b.x) * g, _b.y + (_c.y - _b.y) * g)]
    }

    Shape {
        anchors.fill: parent
        preferredRendererType: Shape.CurveRenderer
        visible: root._check > 0
        ShapePath {
            strokeColor: root.checkColor
            strokeWidth: root.lineWidth
            fillColor: "transparent"
            capStyle: ShapePath.RoundCap
            joinStyle: ShapePath.RoundJoin
            PathPolyline { path: root._pts }
        }
    }
}

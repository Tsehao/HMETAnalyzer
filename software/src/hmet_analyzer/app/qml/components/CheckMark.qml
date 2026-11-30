import QtQuick
import QtQuick.Shapes
import Theme

// Tick mark that draws on (D1 Run done, D4 pipeline done, Steps, Checklist).
// The visible length follows `progress` (0..1) along a two-segment polyline.
// Setting `drawn` to true animates progress 0 -> 1 (motion.emphasis) when `animated`;
// otherwise the tick is shown or hidden instantly. Pass `progress` directly to scrub it.
Item {
    id: root

    property color color: Theme.success
    property real lineWidth: 2
    property real progress: 0
    property bool drawn: false
    property bool animated: true

    // Tick corners in item coordinates (fractions of the box).
    readonly property point _a: Qt.point(0.18 * width, 0.52 * height)
    readonly property point _b: Qt.point(0.42 * width, 0.74 * height)
    readonly property point _c: Qt.point(0.82 * width, 0.28 * height)
    readonly property real _l1: Math.hypot(_b.x - _a.x, _b.y - _a.y)
    readonly property real _l2: Math.hypot(_c.x - _b.x, _c.y - _b.y)
    readonly property real _t: Math.max(0, Math.min(1, progress)) * (_l1 + _l2)

    // Visible part of the tick: the first segment, then the second one as it grows.
    readonly property var _pts: {
        if (_t <= _l1) {
            const f = _l1 > 0 ? _t / _l1 : 0
            return [_a, Qt.point(_a.x + (_b.x - _a.x) * f, _a.y + (_b.y - _a.y) * f)]
        }
        const g = _l2 > 0 ? (_t - _l1) / _l2 : 0
        return [_a, _b, Qt.point(_b.x + (_c.x - _b.x) * g, _b.y + (_c.y - _b.y) * g)]
    }

    implicitWidth: 16
    implicitHeight: 16

    Shape {
        anchors.fill: parent
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            strokeColor: root.progress > 0 ? root.color : "transparent"
            strokeWidth: root.lineWidth
            fillColor: "transparent"
            capStyle: ShapePath.RoundCap
            joinStyle: ShapePath.RoundJoin
            PathPolyline { path: root._pts }
        }
    }

    // D1 / D4 check draw-on (motion.emphasis, emphasized easing).
    NumberAnimation {
        id: drawAnim
        target: root
        property: "progress"
        from: 0
        to: 1
        duration: Theme.motion.emphasis
        easing.type: Easing.Bezier
        easing.bezierCurve: Theme.easing.emphasized
    }

    onDrawnChanged: {
        drawAnim.stop()
        if (drawn && animated) {
            progress = 0
            drawAnim.start()
        } else {
            progress = drawn ? 1 : 0
        }
    }

    Component.onCompleted: progress = drawn ? 1 : 0
}

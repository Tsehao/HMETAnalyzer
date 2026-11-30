import QtQuick
import QtQuick.Shapes
import Theme

// Dashed, hand-drawn style arrow with one spring curl, from `from` to `to` (onboarding tour).
// Positioned in the parent's coordinates: give it the parent's full size.
Item {
    id: root

    property point from: Qt.point(0, 0)
    property point to: Qt.point(0, 0)
    property color color: Theme.primary
    property real lineWidth: 2
    // Arrows shorter than this are not drawn (the curl needs room). Opt-in: guard hints keep 24.
    property real minLength: 24

    readonly property real _dx: to.x - from.x
    readonly property real _dy: to.y - from.y
    readonly property real _len: Math.max(1, Math.sqrt(_dx * _dx + _dy * _dy))
    readonly property real _ux: _dx / _len
    readonly property real _uy: _dy / _len
    // Bulge the curl upwards on screen (or left for vertical arrows).
    // n0 = (-uy, ux) loops clockwise (sweep 1); flip it whenever it would point down / right.
    readonly property bool _flip: _ux > 0.0001 ? true : (_ux < -0.0001 ? false : _uy < 0)
    readonly property real _nx: _flip ? _uy : -_uy
    readonly property real _ny: _flip ? -_ux : _ux
    readonly property int _sweep: _flip ? 0 : 1
    readonly property real _r: Math.max(7, Math.min(12, _len * 0.09))
    readonly property real _px: from.x + _ux * _len * 0.42
    readonly property real _py: from.y + _uy * _len * 0.42
    readonly property real _endCx: to.x - _ux * _len * 0.20 - _nx * _len * 0.07
    readonly property real _endCy: to.y - _uy * _len * 0.20 - _ny * _len * 0.07
    readonly property bool _drawable: _len > minLength

    function _f(v) { return v.toFixed(2) }

    readonly property string _path: {
        if (!_drawable)
            return ""
        const L = _len, ux = _ux, uy = _uy, nx = _nx, ny = _ny, r = _r
        const sx = from.x, sy = from.y, px = _px, py = _py
        const c1x = sx + ux * L * 0.18 + nx * L * 0.10
        const c1y = sy + uy * L * 0.18 + ny * L * 0.10
        const c2x = px - ux * L * 0.14 + nx * L * 0.05
        const c2y = py - uy * L * 0.14 + ny * L * 0.05
        const topX = px + nx * 2 * r, topY = py + ny * 2 * r
        const c3x = px + ux * L * 0.22 - nx * L * 0.08
        const c3y = py + uy * L * 0.22 - ny * L * 0.08
        return "M " + _f(sx) + " " + _f(sy)
            + " C " + _f(c1x) + " " + _f(c1y) + " " + _f(c2x) + " " + _f(c2y) + " " + _f(px) + " " + _f(py)
            + " A " + _f(r) + " " + _f(r) + " 0 0 " + _sweep + " " + _f(topX) + " " + _f(topY)
            + " A " + _f(r) + " " + _f(r) + " 0 0 " + _sweep + " " + _f(px) + " " + _f(py)
            + " C " + _f(c3x) + " " + _f(c3y) + " " + _f(_endCx) + " " + _f(_endCy) + " " + _f(to.x) + " " + _f(to.y)
    }

    // Arrow head follows the last curve segment's end tangent.
    readonly property real _hx: to.x - _endCx
    readonly property real _hy: to.y - _endCy
    readonly property real _hl: Math.max(1, Math.sqrt(_hx * _hx + _hy * _hy))
    readonly property real _ax: _hx / _hl
    readonly property real _ay: _hy / _hl
    readonly property real _head: 9
    readonly property real _cosA: Math.cos(0.5)
    readonly property real _sinA: Math.sin(0.5)
    readonly property point _wingA: Qt.point(
        to.x - _head * (_ax * _cosA - _ay * _sinA),
        to.y - _head * (_ay * _cosA + _ax * _sinA))
    readonly property point _wingB: Qt.point(
        to.x - _head * (_ax * _cosA + _ay * _sinA),
        to.y - _head * (_ay * _cosA - _ax * _sinA))

    Shape {
        anchors.fill: parent
        visible: root._drawable
        preferredRendererType: Shape.CurveRenderer

        ShapePath {
            id: line
            strokeColor: root.color
            strokeWidth: root.lineWidth
            fillColor: "transparent"
            capStyle: ShapePath.RoundCap
            joinStyle: ShapePath.RoundJoin
            strokeStyle: ShapePath.DashLine
            dashPattern: [2.4, 2.6]
            PathSvg { path: root._path }

            NumberAnimation on dashOffset {
                running: root.visible && root._drawable && !Theme.reduceMotion
                from: 5; to: 0
                duration: 700
                loops: Animation.Infinite
            }
        }

        ShapePath {
            strokeColor: root.color
            strokeWidth: root.lineWidth
            fillColor: "transparent"
            capStyle: ShapePath.RoundCap
            joinStyle: ShapePath.RoundJoin
            startX: root._wingA.x
            startY: root._wingA.y
            PathLine { x: root.to.x; y: root.to.y }
            PathLine { x: root._wingB.x; y: root._wingB.y }
        }
    }
}

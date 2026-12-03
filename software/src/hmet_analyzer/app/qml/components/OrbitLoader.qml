import QtQuick
import Theme

// Project-loading orbit (checklist 2.2): 12 dots on a tilted ellipse, shaded by depth.
// Depth maps to dot size (4-10.5 px) and opacity (0.18-1). Colour is dotColor (Theme.primary;
// white over video, see VideoLoadingOverlay).
// One revolution is two motion.loopPulse cycles (3.2 s, close to the reference demo).
// Under reduce motion, or while the window is minimised, the ring stays where it is (static equivalent).
Item {
    id: root

    property int dotCount: 12
    property color dotColor: Theme.primary
    readonly property bool _alive: visible && (Window.window ? Window.window.visibility !== Window.Minimized : true)

    property real phase: 0                  // orbit angle in radians

    readonly property real _rx: 44          // ellipse radii in px
    readonly property real _ry: 17
    readonly property real _tilt: -0.30     // ~ -17 deg perspective tilt

    implicitWidth: 124
    implicitHeight: 82
    width: implicitWidth
    height: implicitHeight

    NumberAnimation on phase {
        from: 0
        to: 2 * Math.PI
        duration: Theme.motion.loopPulse * 2
        loops: Animation.Infinite
        running: root._alive && !Theme.reduceMotion
    }

    Repeater {
        model: root.dotCount

        Rectangle {
            id: dot
            required property int index

            readonly property real angle: root.phase + index * 2 * Math.PI / root.dotCount
            readonly property real depth: (Math.sin(angle) + 1) / 2     // 0 = far side, 1 = near side
            readonly property real dotSize: 4 + depth * 6.5
            readonly property real ex: Math.cos(angle) * root._rx
            readonly property real ey: Math.sin(angle) * root._ry
            readonly property real px: ex * Math.cos(root._tilt) - ey * Math.sin(root._tilt)
            readonly property real py: ex * Math.sin(root._tilt) + ey * Math.cos(root._tilt)

            width: dotSize
            height: dotSize
            radius: dotSize / 2
            color: root.dotColor
            opacity: 0.18 + depth * 0.82
            z: Math.round(depth * 10)
            x: root.width / 2 + px - dotSize / 2
            y: root.height / 2 + py - dotSize / 2
        }
    }
}

import QtQuick
import Theme

// 2 px surface gap + 2 px primary ring around the parent (UI_REDESIGN_PLAN §7 focus state, motion B2).
// Usage: FocusRing { target: parent; shown: parent.activeFocus && parent.focusReason... ; radius: parent.radius }
Rectangle {
    id: ring
    property Item target: parent
    property bool shown: target ? target.activeFocus : false
    property real targetRadius: Theme.rMd
    // Primary by default; callers on dark surfaces (tour dim) pass a light colour.
    property color ringColor: Theme.primary

    anchors.fill: target
    anchors.margins: -(Theme.focusRing.gap + Theme.focusRing.width)
    radius: targetRadius + Theme.focusRing.gap + Theme.focusRing.width
    color: "transparent"
    border.width: Theme.focusRing.width
    border.color: ring.ringColor
    opacity: shown ? 1 : 0
    visible: opacity > 0
    z: 100
    Behavior on opacity { NumberAnimation { duration: Theme.motion.fast; easing.type: Easing.OutCubic } }
}

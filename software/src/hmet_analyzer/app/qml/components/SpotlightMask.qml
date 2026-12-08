import QtQuick
import Theme

// Dim layer with a rounded cut-out over `holeRect` (onboarding tour / guard hints).
// The cut-out is a transparent Rectangle with a very wide border: antialiased, no shader,
// and safe inside QQuickWidget (no FBO effects). `closed` fades the cut-out shut so the
// highlight can disappear before it moves.
Item {
    id: root

    property rect holeRect: Qt.rect(0, 0, 0, 0)
    property bool hasHole: false
    property real holeRadius: Theme.rLg
    property color dimColor: Qt.rgba(0.0588, 0.0902, 0.1647, 0.80)
    property bool closed: false

    readonly property real _bleed: Math.max(width, height) * 2 + 64
    // Without a target the hole collapses to the centre so the whole window dims.
    readonly property rect _hole: hasHole ? holeRect
                                          : Qt.rect(width / 2, height / 2, 0, 0)

    Rectangle {
        x: root._hole.x - root._bleed
        y: root._hole.y - root._bleed
        width: root._hole.width + 2 * root._bleed
        height: root._hole.height + 2 * root._bleed
        radius: (root.hasHole ? root.holeRadius : 0) + root._bleed
        color: "transparent"
        border.width: root._bleed
        border.color: root.dimColor
    }

    // Fills the cut-out while a step swaps, so the old highlight fades out in place.
    Rectangle {
        visible: root.hasHole
        x: root._hole.x
        y: root._hole.y
        width: root._hole.width
        height: root._hole.height
        radius: root.holeRadius
        color: root.dimColor
        opacity: root.closed ? 1 : 0
        Behavior on opacity {
            NumberAnimation { duration: Theme.fade(Theme.motion.fast); easing.type: Easing.OutCubic }
        }
    }
}

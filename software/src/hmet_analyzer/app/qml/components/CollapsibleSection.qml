import QtQuick
import Theme

// Collapsible section (sheet "Collapsible section", .collapse-row / .collapse-body).
//   CollapsibleSection { title: "Advanced"; hint: "3 hidden"; expanded: false; Button {...} }
// Content stays interactive as soon as the user clicks; only the reveal is animated.
Item {
    id: root

    property string title: ""
    property string hint: ""
    property bool expanded: false
    property bool forceHover: false
    // Body content (default slot).
    default property alias content: inner.data

    implicitWidth: 320
    height: header.height + reveal.height

    // Internal items go through data: so they are not captured by the default content slot.
    data: [
        Item {
            id: header
            width: root.width
            // Dense: these sections live in side-panel settings trays.
            height: 30
            activeFocusOnTab: true
            Keys.onSpacePressed: root.expanded = !root.expanded
            Keys.onReturnPressed: root.expanded = !root.expanded

            readonly property bool hovered: hover.hovered || root.forceHover

            HoverHandler { id: hover }
            TapHandler {
                onTapped: root.expanded = !root.expanded
            }

            Icon {
                id: chev
                x: 0
                anchors.verticalCenter: parent.verticalCenter
                name: "chev-right"
                size: 16
                color: header.hovered ? Theme.textPrimary : Theme.textMuted
                // B7 chevron rotate
                rotation: root.expanded ? 90 : 0
                Behavior on rotation {
                    NumberAnimation { duration: Theme.move(Theme.motion.base); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard }
                }
            }
            Text {
                x: chev.x + chev.width + 8
                anchors.verticalCenter: parent.verticalCenter
                text: root.title
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsControl
                font.weight: Theme.weightSemibold
                color: header.hovered ? Theme.textPrimary : Theme.textSecondary
            }
            Text {
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                visible: root.hint !== ""
                text: root.hint
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsHelper
                font.weight: Theme.weightMedium
                color: Theme.textMuted
            }
            FocusRing {
                target: header
                targetRadius: Theme.rSm
            }
        },
        Item {
            id: reveal
            y: header.height
            width: root.width
            clip: true
            // B7 height reveal
            height: root.expanded ? inner.height + 4 : 0
            Behavior on height {
                NumberAnimation { duration: Theme.move(Theme.motion.base); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard }
            }

            Column {
                id: inner
                x: 24
                y: 2
                width: reveal.width - 24
                spacing: 6
            }
        },
        // M10: the content fades in once the height is half open and out early on close.
        ContentReveal {
            target: inner
            shown: root.expanded
            duration: Theme.motion.base
        }
    ]
}

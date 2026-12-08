import QtQuick
import Theme

// IconButton (sheet .icon-btn). 32 x 32 by default (`size`). `bordered` adds the surface + border.
// `checkable` + `checked` give a toggle look (primarySubtle). `tooltip` shows a Tooltip after ~500 ms of hover.
Item {
    id: root

    property string icon: ""
    property int size: 32
    property bool bordered: false
    property string tooltip: ""
    property bool checkable: false
    property bool checked: false

    // Gallery hooks
    property bool forceHover: false
    property bool forcePressed: false
    property bool forceFocus: false

    property bool tipShown: false

    signal clicked()

    readonly property bool down: enabled && (tap.pressed || forcePressed)
    readonly property bool hot: enabled && (hover.hovered || forceHover)
    readonly property int iconSize: size >= 32 ? 18 : 16

    function activate() {
        if (!enabled)
            return
        if (checkable)
            checked = !checked
        clicked()
    }

    width: size
    height: size
    implicitWidth: size
    implicitHeight: size
    activeFocusOnTab: true
    opacity: enabled ? 1 : 0.45

    Keys.onSpacePressed: root.activate()
    Keys.onReturnPressed: root.activate()
    Keys.onEnterPressed: root.activate()

    // Drawn parts live in `face`, which takes the press scale 0.96 (sheet .icon-btn.is-pressed).
    // The handlers stay on the still root so the hit area never shrinks under the pointer
    // (docs/agents/QML_INTERACTION_RULES.md, rule 1).
    Item {
        id: face
        anchors.fill: parent
        scale: root.down ? 0.96 : 1
        Behavior on scale { NumberAnimation { duration: Theme.motion.instant } }

        // B1 hover background tint (fast)
        Rectangle {
            id: bg
            anchors.fill: parent
            radius: Theme.rSm
            color: root.checked ? Theme.primarySubtle
                : root.down ? Theme.bgSubtle
                : root.hot ? Theme.bgHover
                : root.bordered ? Theme.bgSurface : "transparent"
            border.width: 1
            border.color: root.checked ? Theme.primaryBorder
                : root.bordered ? ((root.hot || root.down) ? Theme.borderStrong : Theme.borderDefault)
                : "transparent"
            Behavior on color { ColorAnimation { duration: Theme.motion.fast } }
            Behavior on border.color { ColorAnimation { duration: Theme.motion.fast } }
        }

        FocusRing {
            target: bg
            shown: root.activeFocus || root.forceFocus
            targetRadius: Theme.rSm
        }

        Icon {
            anchors.centerIn: parent
            name: root.icon
            size: root.iconSize
            color: root.checked ? Theme.primary
                : (root.hot || root.down) ? Theme.textPrimary : Theme.textSecondary
        }
    }

    HoverHandler {
        id: hover
        enabled: root.enabled
        onHoveredChanged: {
            root.tipShown = false
            if (hovered && root.tooltip !== "")
                tipTimer.restart()
            else
                tipTimer.stop()
        }
    }

    Timer {
        id: tipTimer
        interval: 500
        onTriggered: root.tipShown = true
    }

    TapHandler {
        id: tap
        enabled: root.enabled
        onTapped: root.activate()
    }

    Tooltip {
        target: root
        text: root.tooltip
        shown: root.tipShown && root.tooltip !== ""
    }
}

import QtQuick
import Theme

// Chip toggle (sheet .chip): 30 px pill. On = primarySubtle background, primaryBorder border, primary text.
// B3 for chips: colour change, fast. swatchColor (optional) adds a data colour dot.
Item {
    id: root

    property string text: ""
    property string icon: ""
    property color swatchColor: "transparent"
    property bool checked: false

    // Gallery hooks
    property bool forceHover: false
    property bool forceFocus: false

    readonly property bool hot: enabled && (hover.hovered || forceHover)
    readonly property color fg: checked ? Theme.primary : (hot ? Theme.textPrimary : Theme.textSecondary)

    signal toggled(bool checked)

    function flip() {
        checked = !checked
        toggled(checked)
    }

    implicitWidth: row.implicitWidth + 20
    implicitHeight: 30
    width: implicitWidth
    height: implicitHeight
    activeFocusOnTab: true
    opacity: enabled ? 1 : 0.45

    Keys.onSpacePressed: root.flip()
    Keys.onReturnPressed: root.flip()

    Rectangle {
        id: bg
        anchors.fill: parent
        radius: height / 2
        color: root.checked ? (root.hot ? Theme.primaryBorder : Theme.primarySubtle)
            : (root.hot ? Theme.bgHover : Theme.bgSurface)
        border.width: 1
        border.color: root.checked ? Theme.primaryBorder
            : (root.hot ? Theme.borderStrong : Theme.borderDefault)
        // B3 colour change (fast)
        Behavior on color { ColorAnimation { duration: Theme.motion.fast } }
        Behavior on border.color { ColorAnimation { duration: Theme.motion.fast } }
    }

    FocusRing {
        target: bg
        shown: root.activeFocus || root.forceFocus
        targetRadius: height / 2
    }

    HoverHandler {
        id: hover
        enabled: root.enabled
    }
    TapHandler {
        enabled: root.enabled
        onTapped: root.flip()
    }

    Row {
        id: row
        anchors.centerIn: parent
        height: root.height
        spacing: 6

        Item {
            width: 8
            height: root.height
            visible: root.swatchColor.a > 0
            Rectangle {
                anchors.centerIn: parent
                width: 8
                height: 8
                radius: height / 2
                color: root.swatchColor
            }
        }
        Item {
            width: 14
            height: root.height
            visible: root.icon !== ""
            Icon {
                anchors.centerIn: parent
                name: root.icon
                size: 14
                color: root.fg
            }
        }
        Text {
            height: root.height
            verticalAlignment: Text.AlignVCenter
            text: root.text
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsControlSm
            font.weight: root.checked ? Theme.weightSemibold : Theme.weightMedium
            color: root.fg
            Behavior on color { ColorAnimation { duration: Theme.motion.fast } }
        }
    }
}

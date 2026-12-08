import QtQuick
import Theme

// Text input (sheet .input, section 2). Height 36, radius rSm.
// Hover: borderStrong. Focus: primary border + FocusRing. errorText: danger border + message below.
// search: bgSubtle, no border, search icon (turns bgSurface + primary border on focus).
Item {
    id: root

    property alias text: field.text
    property string placeholderText: ""
    property string leadingIcon: ""
    property bool search: false
    property string errorText: ""

    // Gallery hooks
    property bool forceHover: false
    property bool forceFocus: false

    signal edited(string text)
    signal accepted()

    readonly property bool focused: field.activeFocus || forceFocus
    readonly property bool hot: enabled && (hover.hovered || forceHover)
    readonly property bool hasError: errorText !== ""

    function focusField() {
        field.forceActiveFocus()
        field.cursorPosition = field.length
    }

    implicitWidth: 200
    implicitHeight: column.implicitHeight
    opacity: enabled ? 1 : 0.45

    Column {
        id: column
        width: root.width
        spacing: 6

        Rectangle {
            id: box
            width: column.width
            height: 36
            radius: Theme.rSm
            color: (root.search && !root.focused) ? Theme.bgSubtle : Theme.bgSurface
            border.width: 1
            border.color: root.hasError ? Theme.danger
                : root.focused ? Theme.primary
                : root.search ? "transparent"
                : root.hot ? Theme.borderStrong
                : Theme.borderDefault
            Behavior on border.color { ColorAnimation { duration: Theme.motion.fast } }

            HoverHandler {
                id: hover
                enabled: root.enabled
            }

            // Sits below the TextInput so clicks on the padding focus the field.
            MouseArea {
                anchors.fill: parent
                onPressed: field.forceActiveFocus()
            }

            Icon {
                id: lead
                x: 10
                anchors.verticalCenter: parent.verticalCenter
                name: root.search ? "search" : root.leadingIcon
                size: 16
                color: Theme.textMuted
            }

            TextInput {
                id: field
                x: lead.visible ? lead.x + lead.width + 8 : 10
                width: box.width - x - 10
                anchors.verticalCenter: parent.verticalCenter
                clip: true
                selectByMouse: true
                enabled: root.enabled
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsControl
                color: Theme.textPrimary
                selectionColor: Theme.primaryBorder
                selectedTextColor: Theme.textPrimary
                onTextEdited: root.edited(text)
                onAccepted: root.accepted()
            }

            Text {
                x: field.x
                width: field.width
                anchors.verticalCenter: parent.verticalCenter
                visible: field.text.length === 0 && root.placeholderText !== ""
                text: root.placeholderText
                elide: Text.ElideRight
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsControl
                color: Theme.textMuted
            }

            FocusRing {
                target: box
                shown: root.focused
                targetRadius: Theme.rSm
            }
        }

        Row {
            visible: root.hasError
            spacing: 4

            Icon {
                name: "alert"
                size: 12
                color: Theme.danger
            }
            Text {
                text: root.errorText
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsHelper
                color: Theme.textSecondary
            }
        }
    }
}

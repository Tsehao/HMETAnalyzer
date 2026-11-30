import QtQuick
import Theme

// Toast card (sheet .toast): 360 px, bgSurface, 1 px border, radius rMd, popover shadow.
//   Toast { tone: "success" | "error" | "info"; title: "Mapping finished"; text: "SYNC-4 · 3 AOIs written" }
// Tone sets the icon colour: success check-circle, error alert, info info.
// Timing and stacking live in ToastHost.
Item {
    id: root

    property string tone: "info"
    property string title: ""
    property string text: ""
    property bool closable: true
    signal closeRequested()

    readonly property color toneColor: tone === "success" ? Theme.success
                                       : (tone === "error" ? Theme.danger : Theme.primary)
    readonly property string toneIcon: tone === "success" ? "check-circle"
                                       : (tone === "error" ? "alert" : "info")

    width: 360
    height: body.height

    // Popover shadow (Theme.shadowPopover) as stepped translucent layers.
    Repeater {
        model: [6, 4, 2]
        Rectangle {
            required property int modelData
            x: -modelData
            y: Theme.shadowPopover.y - modelData
            width: body.width + modelData * 2
            height: body.height + modelData * 2
            radius: body.radius + modelData
            color: Theme.shadowPopover.color
            opacity: 0.5
        }
    }

    Rectangle {
        id: body
        width: root.width
        height: textCol.height + 24
        radius: Theme.rMd
        color: Theme.bgSurface
        border.width: 1
        border.color: Theme.borderDefault

        Icon {
            id: ic
            x: 14
            y: 12
            name: root.toneIcon
            color: root.toneColor
            size: 18
        }
        Column {
            id: textCol
            x: 42
            y: 12
            width: body.width - 42 - (root.closable ? 40 : 14)
            spacing: 2

            Text {
                width: parent.width
                visible: text !== ""
                text: root.title
                wrapMode: Text.WordWrap
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsControl
                font.weight: Theme.weightSemibold
                lineHeight: Theme.lhTight
                color: Theme.textPrimary
            }
            Text {
                width: parent.width
                visible: text !== ""
                text: root.text
                wrapMode: Text.WordWrap
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsHelper
                lineHeight: Theme.lhNormal
                color: Theme.textSecondary
            }
        }

        IconButton {
            visible: root.closable
            x: body.width - width - 8
            y: 8
            icon: "x"
            tooltip: qsTr("Dismiss")
            onClicked: root.closeRequested()
        }
    }
}

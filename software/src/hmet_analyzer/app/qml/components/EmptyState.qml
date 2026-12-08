import QtQuick
import Theme

// Centred empty state (sheet "Empty state"): 40 px bgSubtle circle with an icon, title, text, optional action.
//   EmptyState { icon: "film"; title: "No recordings yet"; text: "Import a gaze recording to start."
//                actionText: "Import recording"; onActionTriggered: ... }
Item {
    id: root

    property string icon: ""
    property string title: ""
    property string text: ""
    property string actionText: ""
    signal actionTriggered()

    implicitWidth: 360
    height: col.height

    Column {
        id: col
        width: parent.width
        spacing: Theme.sp3

        Item {
            width: col.width
            height: 40
            visible: root.icon !== ""
            Rectangle {
                anchors.horizontalCenter: parent.horizontalCenter
                width: 40
                height: 40
                radius: height / 2
                color: Theme.bgSubtle
                Icon {
                    anchors.centerIn: parent
                    name: root.icon
                    size: 20
                    color: Theme.textSecondary
                }
            }
        }
        Item {
            width: col.width
            height: titleT.height
            visible: root.title !== ""
            Text {
                id: titleT
                anchors.horizontalCenter: parent.horizontalCenter
                width: Math.min(parent.width, 360)
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                text: root.title
                font.family: Theme.fontDisplay
                font.pixelSize: Theme.fsSection
                font.weight: Theme.weightSemibold
                color: Theme.textPrimary
            }
        }
        Item {
            width: col.width
            height: textT.height
            visible: root.text !== ""
            Text {
                id: textT
                anchors.horizontalCenter: parent.horizontalCenter
                width: Math.min(parent.width, 360)
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                text: root.text
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsHelper
                lineHeight: Theme.lhNormal
                color: Theme.textMuted
            }
        }
        Item {
            width: col.width
            height: actionBtn.height
            visible: root.actionText !== ""
            Button {
                id: actionBtn
                anchors.horizontalCenter: parent.horizontalCenter
                text: root.actionText
                size: "sm"
                variant: "secondary"
                onClicked: root.actionTriggered()
            }
        }
    }
}

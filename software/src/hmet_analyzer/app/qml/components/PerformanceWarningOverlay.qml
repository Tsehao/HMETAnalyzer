import QtQuick
import QtQuick.Layouts
import Theme

// Compact in-page 1-sentence warning modal shown on low-spec hardware before slow runs.
Rectangle {
    id: root

    property bool shown: false
    property string title: ""
    property string message: ""
    property bool severe: false
    property string primaryActionText: ""
    property string continueText: qsTr("Continue anyway")
    property string cancelText: qsTr("Cancel")

    signal cancelled()
    signal continued()
    signal primaryActionClicked()

    visible: shown
    anchors.fill: parent
    color: "#590F172A"
    z: 40

    MouseArea {
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.AllButtons
        onClicked: {}
    }

    Rectangle {
        anchors.centerIn: parent
        width: Math.min(430, Math.max(300, parent.width - 48))
        height: cardCol.implicitHeight
        radius: Theme.rLg
        color: Theme.bgSurface
        border.width: 1
        border.color: Theme.borderDefault
        clip: true

        Column {
            id: cardCol
            width: parent.width

            Item {
                width: parent.width
                height: Math.max(54, headRow.implicitHeight + 22)
                RowLayout {
                    id: headRow
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.leftMargin: 20
                    anchors.rightMargin: 20
                    spacing: Theme.sp3

                    Rectangle {
                        width: 30
                        height: 30
                        radius: height / 2
                        color: root.severe ? Theme.dangerSubtle : Theme.warningSubtle
                        border.width: 1
                        border.color: root.severe ? "#FCA5A5" : "#FCD34D"

                        Icon {
                            anchors.centerIn: parent
                            name: "alert"
                            size: 16
                            color: root.severe ? Theme.danger : Theme.warning
                        }
                    }

                    Text {
                        Layout.fillWidth: true
                        text: root.title
                        wrapMode: Text.WordWrap
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Theme.weightSemibold
                        color: Theme.textPrimary
                    }
                }
            }

            Item {
                width: parent.width
                height: msgText.implicitHeight + 18
                Text {
                    id: msgText
                    x: 20
                    y: 2
                    width: parent.width - 40
                    text: root.message
                    wrapMode: Text.WordWrap
                    lineHeight: Theme.lhNormal
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    color: Theme.textSecondary
                }
            }

            Item {
                width: parent.width
                height: 54
                Rectangle {
                    anchors.fill: parent
                    color: Theme.bgCanvas
                    bottomLeftRadius: Theme.rLg
                    bottomRightRadius: Theme.rLg
                }
                Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    height: 1
                    color: Theme.borderDefault
                }
                Row {
                    anchors.right: parent.right
                    anchors.rightMargin: 20
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: Theme.sp2

                    Button {
                        text: root.cancelText
                        variant: "ghost"
                        size: "sm"
                        onClicked: root.cancelled()
                    }
                    Button {
                        text: root.continueText
                        variant: root.primaryActionText !== "" ? "secondary" : "primary"
                        size: "sm"
                        onClicked: root.continued()
                    }
                    Button {
                        visible: root.primaryActionText !== ""
                        text: root.primaryActionText
                        variant: "primary"
                        size: "sm"
                        onClicked: root.primaryActionClicked()
                    }
                }
            }
        }
    }
}

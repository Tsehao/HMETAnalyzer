import QtQuick
import QtQuick.Layouts
import Theme
import components

// Full-window modal alert overlay hosted by ShellView (E5 Dialog geometry & motion).
// Reads `shell.alertOpen`, `shell.alertTitle`, `shell.alertMessage`, `shell.alertActionLabel`,
// `shell.alertDismissLabel` from ShellController.
Item {
    id: root

    signal closeFinished()

    property bool _openShown: false

    Connections {
        target: shell
        function onAlertChanged() {
            if (shell.alertOpen) {
                root._openShown = true
                closeAnim.stop()
                if (Theme.reduceMotion) {
                    scrim.opacity = 1
                    panelGroup.opacity = 1
                    panelGroup.scale = 1
                } else {
                    scrim.opacity = 0
                    panelGroup.opacity = 0
                    panelGroup.scale = 0.96
                    openAnim.restart()
                }
            } else if (root._openShown) {
                root._openShown = false
                openAnim.stop()
                if (Theme.reduceMotion) {
                    scrim.opacity = 0
                    panelGroup.opacity = 0
                    panelGroup.scale = 0.96
                    root.closeFinished()
                } else {
                    closeAnim.restart()
                }
            }
        }
    }

    ParallelAnimation {
        id: openAnim
        NumberAnimation {
            target: scrim; property: "opacity"; to: 1
            duration: Theme.dur(Theme.motion.page)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
        }
        NumberAnimation {
            target: panelGroup; property: "opacity"; to: 1
            duration: Theme.dur(Theme.motion.page)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
        }
        NumberAnimation {
            target: panelGroup; property: "scale"; to: 1
            duration: Theme.dur(Theme.motion.page)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
        }
    }

    ParallelAnimation {
        id: closeAnim
        NumberAnimation {
            target: scrim; property: "opacity"; to: 0
            duration: Theme.dur(Theme.motion.fast)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
        }
        NumberAnimation {
            target: panelGroup; property: "opacity"; to: 0
            duration: Theme.dur(Theme.motion.fast)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
        }
        onFinished: {
            if (!shell.alertOpen)
                root.closeFinished()
        }
    }

    Rectangle {
        id: scrim
        anchors.fill: parent
        color: Qt.rgba(0.0588, 0.0902, 0.1647, 0.35)
        opacity: shell.alertOpen ? 1 : 0

        // Absorb pointer events while modal alert is open.
        MouseArea {
            anchors.fill: parent
            hoverEnabled: true
            acceptedButtons: Qt.AllButtons
            onClicked: {}
        }
    }

    Item {
        id: panelGroup
        anchors.centerIn: parent
        width: Math.min(440, Math.max(300, root.width - 48))
        height: card.height
        transformOrigin: Item.Center
        opacity: shell.alertOpen ? 1 : 0
        scale: shell.alertOpen ? 1 : 0.96

        // Vector layered drop shadow matching TaskCentrePanel.
        Rectangle {
            x: -4; y: 4; width: card.width + 8; height: card.height + 12
            radius: Theme.rLg + 4
            color: Qt.rgba(0.0588, 0.0902, 0.1647, 0.05)
        }
        Rectangle {
            x: -2; y: 2; width: card.width + 4; height: card.height + 6
            radius: Theme.rLg + 2
            color: Qt.rgba(0.0588, 0.0902, 0.1647, 0.08)
        }

        Rectangle {
            id: card
            width: parent.width
            height: cardCol.implicitHeight
            radius: Theme.rLg
            color: Theme.bgSurface
            border.width: 1
            border.color: Theme.borderDefault
            clip: true

            Column {
                id: cardCol
                width: parent.width

                // Header with amber warning badge + title
                Item {
                    width: parent.width
                    height: 60

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 24
                        anchors.rightMargin: 24
                        spacing: Theme.sp3

                        Rectangle {
                            width: 34
                            height: 34
                            radius: 17
                            color: "#FEF3C7"
                            border.width: 1
                            border.color: "#FCD34D"

                            Icon {
                                anchors.centerIn: parent
                                name: "alert"
                                size: 18
                                color: "#D97706"
                            }
                        }

                        Text {
                            Layout.fillWidth: true
                            text: shell.alertTitle
                            elide: Text.ElideRight
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCardTitle
                            font.weight: Font.DemiBold
                            color: Theme.textPrimary
                        }
                    }
                }

                // Body message
                Item {
                    width: parent.width
                    height: msgText.implicitHeight + 28

                    Text {
                        id: msgText
                        x: 24
                        y: 6
                        width: parent.width - 48
                        text: shell.alertMessage
                        wrapMode: Text.WordWrap
                        lineHeight: 1.45
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        color: Theme.textSecondary
                    }
                }

                // Footer strip (Dialog.qml geometry)
                Item {
                    width: parent.width
                    height: 58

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
                        anchors.rightMargin: 24
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: Theme.sp2

                        Button {
                            text: shell.alertDismissLabel || qsTr("Close")
                            variant: "secondary"
                            onClicked: shell.dismissAlert()
                        }

                        Button {
                            visible: shell.alertActionLabel !== ""
                            text: shell.alertActionLabel
                            variant: "primary"
                            onClicked: shell.acceptAlertAction()
                        }
                    }
                }
            }
        }
    }
}

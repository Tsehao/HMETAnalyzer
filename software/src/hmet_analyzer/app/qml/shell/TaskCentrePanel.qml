import QtQuick
import Theme
import components

// Task centre panel (D10 content): hosted by ShellView as a transparent-padded overlay
// below the top-bar button so it paints crisp shadows and animates smoothly on open/close.
// Rows are the shared TaskCentreList; `shell` is the ShellController context property.
Item {
    id: root

    readonly property int _padX: 12
    readonly property int _padTop: 6
    readonly property int _padBottom: 16

    signal closeFinished()

    width: 360 + 2 * _padX
    height: card.height + _padTop + _padBottom

    Connections {
        target: shell
        function onTaskCentreOpenChanged() {
            if (shell.taskCentreOpen) {
                closeAnim.stop()
                if (Theme.reduceMotion) {
                    panelGroup.opacity = 1
                    panelGroup.scale = 1
                    slideY.y = 0
                } else {
                    panelGroup.opacity = 0
                    panelGroup.scale = 0.96
                    slideY.y = -6
                    openAnim.restart()
                }
            } else {
                openAnim.stop()
                if (Theme.reduceMotion) {
                    panelGroup.opacity = 0
                    panelGroup.scale = 0.97
                    slideY.y = -4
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
            target: panelGroup; property: "opacity"; to: 1
            duration: Theme.dur(Theme.motion.base)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
        NumberAnimation {
            target: panelGroup; property: "scale"; to: 1
            duration: Theme.dur(Theme.motion.base)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
        NumberAnimation {
            target: slideY; property: "y"; to: 0
            duration: Theme.dur(Theme.motion.base)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
    }

    ParallelAnimation {
        id: closeAnim
        NumberAnimation {
            target: panelGroup; property: "opacity"; to: 0
            duration: Theme.dur(Theme.motion.fast)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
        }
        NumberAnimation {
            target: panelGroup; property: "scale"; to: 0.97
            duration: Theme.dur(Theme.motion.fast)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
        }
        NumberAnimation {
            target: slideY; property: "y"; to: -4
            duration: Theme.dur(Theme.motion.fast)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
        }
        onFinished: {
            if (!shell.taskCentreOpen)
                root.closeFinished()
        }
    }

    Item {
        id: panelGroup
        x: root._padX
        y: root._padTop
        width: 360
        height: card.height
        transformOrigin: Item.TopRight
        opacity: shell.taskCentreOpen ? 1 : 0
        scale: shell.taskCentreOpen ? 1 : 0.96
        transform: Translate {
            id: slideY
            y: shell.taskCentreOpen ? 0 : -6
        }

        // Vector layered shadow avoiding QQuickWidget MultiEffect FBO colour artifacts.
        Rectangle {
            x: -3; y: 2; width: card.width + 6; height: card.height + 8
            radius: Theme.rMd + 4
            color: Qt.rgba(0.0588, 0.0902, 0.1647, 0.03)
        }
        Rectangle {
            x: -2; y: 2; width: card.width + 4; height: card.height + 5
            radius: Theme.rMd + 2
            color: Qt.rgba(0.0588, 0.0902, 0.1647, 0.05)
        }
        Rectangle {
            x: -1; y: 1; width: card.width + 2; height: card.height + 3
            radius: Theme.rMd + 1
            color: Qt.rgba(0.0588, 0.0902, 0.1647, 0.07)
        }

        Rectangle {
            id: card
            width: 360
            height: column.height
            radius: Theme.rMd
            color: Theme.bgSurface
            border.width: 1
            border.color: Theme.borderDefault

            Column {
                id: column
                width: card.width

                Item {
                    width: parent.width
                    height: 40
                    Text {
                        anchors.left: parent.left
                        anchors.leftMargin: Theme.sp3
                        anchors.verticalCenter: parent.verticalCenter
                        text: shell.strings.tasks
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                }

                Rectangle {
                    width: parent.width
                    height: 1
                    color: Theme.borderDefault
                }

                TaskCentreList {
                    width: parent.width
                    model: shell.tasks
                    emptyText: shell.strings.noTasksRunning || qsTr("No tasks running")
                    onRetryRequested: (index) => shell.retryTask(index)
                }

                Rectangle {
                    width: parent.width
                    height: 1
                    color: Theme.borderDefault
                }

                // Footer: Run Monitor link and the footer line (empty until a status source exists).
                Item {
                    width: parent.width
                    height: 40

                    Text {
                        id: link
                        anchors.left: parent.left
                        anchors.leftMargin: Theme.sp3
                        anchors.verticalCenter: parent.verticalCenter
                        text: shell.strings.openRunMonitor
                        color: linkArea.containsMouse ? Theme.primaryHover : Theme.primary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        font.weight: Font.DemiBold
                        MouseArea {
                            id: linkArea
                            anchors.fill: parent
                            anchors.margins: -4
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: shell.openRunMonitor()
                        }
                    }

                    Text {
                        anchors.right: parent.right
                        anchors.rightMargin: Theme.sp3
                        anchors.verticalCenter: parent.verticalCenter
                        visible: shell.footerText !== ""
                        text: shell.footerText
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }
            }
        }
    }
}

import QtQuick
import QtQuick.Shapes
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
    // True once a close has finished (and before the first open).
    property bool _hidden: true

    width: 360 + 2 * _padX
    height: card.height + _padTop + _padBottom

    Connections {
        target: shell
        function onTaskCentreOpenChanged() {
            if (shell.taskCentreOpen) {
                // Interruption (M9): start values only when the panel is fully hidden; an open
                // while the close still runs grows back from the current frame.
                // (The opacity binding may already read 1 here, so a flag says "hidden".)
                const hidden = root._hidden && !closeAnim.running
                root._hidden = false
                closeAnim.stop()
                if (hidden) {
                    // Reduced motion: no scale or slide, only the short fade.
                    panelGroup.opacity = 0
                    panelGroup.scale = Theme.reduceMotion ? 1 : 0.96
                    slideY.y = Theme.reduceMotion ? 0 : -6
                }
                openAnim.restart()
            } else {
                openAnim.stop()
                closeAnim.restart()
            }
        }
    }

    ParallelAnimation {
        id: openAnim
        NumberAnimation {
            target: panelGroup; property: "opacity"; to: 1
            duration: Theme.fade(Theme.motion.base)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
        NumberAnimation {
            target: panelGroup; property: "scale"; to: 1
            duration: Theme.move(Theme.motion.base)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
        NumberAnimation {
            target: slideY; property: "y"; to: 0
            duration: Theme.move(Theme.motion.base)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
    }

    ParallelAnimation {
        id: closeAnim
        NumberAnimation {
            target: panelGroup; property: "opacity"; to: 0
            duration: Theme.fade(Theme.motion.fast)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
        }
        NumberAnimation {
            target: panelGroup; property: "scale"; to: Theme.reduceMotion ? 1 : 0.97
            duration: Theme.move(Theme.motion.fast)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
        }
        NumberAnimation {
            target: slideY; property: "y"; to: Theme.reduceMotion ? 0 : -4
            duration: Theme.move(Theme.motion.fast)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
        }
        onFinished: {
            if (!shell.taskCentreOpen) {
                root._hidden = true
                root.closeFinished()
            }
        }
    }

    Item {
        id: panelGroup
        objectName: "taskPanelGroup"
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

                // Header: title and, while batch downloads run, a ghost "Stop all".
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
                    Button {
                        objectName: "taskStopAllButton"
                        anchors.right: parent.right
                        anchors.rightMargin: Theme.sp2
                        anchors.verticalCenter: parent.verticalCenter
                        visible: shell.downloadSummary.canStop === true
                        variant: "ghost"
                        size: "sm"
                        text: qsTr("Stop all")
                        onClicked: shell.stopDownloads()
                    }
                }

                // Batch download summary (graphite card): ring, title and detail.
                Item {
                    width: column.width
                    height: shell.downloadSummary.visible === true ? summary.height + 2 * Theme.sp2 : 0
                Rectangle {
                    id: summary
                    objectName: "taskSummaryCard"
                    x: Theme.sp2
                    y: Theme.sp2
                    width: column.width - 2 * Theme.sp2
                    height: 64
                    visible: shell.downloadSummary.visible === true
                    radius: Theme.rMd
                    color: Theme.primary
                    readonly property bool clean: shell.downloadSummary.clean === true
                    readonly property real progress: Math.max(0, Math.min(1, Number(shell.downloadSummary.progress) || 0))

                    Item {
                        id: ring
                        x: Theme.sp3
                        anchors.verticalCenter: parent.verticalCenter
                        width: 30
                        height: 30

                        Shape {
                            anchors.fill: parent
                            preferredRendererType: Shape.CurveRenderer
                            ShapePath {
                                strokeColor: Qt.rgba(1, 1, 1, 0.2)
                                strokeWidth: 3
                                fillColor: "transparent"
                                capStyle: ShapePath.RoundCap
                                PathAngleArc { centerX: 15; centerY: 15; radiusX: 13.5; radiusY: 13.5; startAngle: 0; sweepAngle: 360 }
                            }
                            ShapePath {
                                strokeColor: Theme.textOnPrimary
                                strokeWidth: 3
                                fillColor: "transparent"
                                capStyle: ShapePath.RoundCap
                                PathAngleArc {
                                    centerX: 15; centerY: 15; radiusX: 13.5; radiusY: 13.5
                                    startAngle: -90
                                    sweepAngle: summary.progress * 360
                                    Behavior on sweepAngle { NumberAnimation { duration: Theme.dur(Theme.motion.base); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard } }
                                }
                            }
                        }
                        // Clean finish: a white disc grows over the ring and a dark tick is drawn.
                        Rectangle {
                            id: disc
                            anchors.centerIn: parent
                            width: 26
                            height: 26
                            radius: height / 2
                            color: Theme.textOnPrimary
                            scale: summary.clean ? 1 : 0
                            Behavior on scale { NumberAnimation { duration: Theme.dur(Theme.motion.base); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate } }
                            CheckMark {
                                anchors.centerIn: parent
                                width: 16
                                height: 16
                                color: Theme.primary
                                lineWidth: 2.2
                                drawn: summary.clean
                            }
                        }
                    }

                    Column {
                        anchors.left: ring.right
                        anchors.leftMargin: Theme.sp3
                        anchors.right: parent.right
                        anchors.rightMargin: Theme.sp3
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 2
                        Text {
                            width: parent.width
                            text: shell.downloadSummary.title || ""
                            elide: Text.ElideRight
                            maximumLineCount: 1
                            color: Theme.textOnPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: Font.DemiBold
                        }
                        Text {
                            width: parent.width
                            text: shell.downloadSummary.detail || ""
                            elide: Text.ElideRight
                            maximumLineCount: 1
                            color: Theme.primaryBorder
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }
                }
                }

                TaskCentreList {
                    id: taskList
                    width: parent.width
                    model: shell.tasks
                    showing: shell.taskCentreOpen
                    followRunning: true
                    emptyText: shell.strings.noTasksRunning || qsTr("No tasks running")
                    onRetryRequested: (index) => shell.retryTask(index)
                    onSkipRequested: (index) => shell.skipTask(index)
                }

                // Restart hint after PyTorch, and the retry button for failed or unfinished items.
                Item {
                    width: column.width
                    height: (shell.downloadSummary.restartHint || "") !== "" ? hintBox.height + 2 * Theme.sp2 : 0
                Rectangle {
                    id: hintBox
                    objectName: "taskRestartHint"
                    x: Theme.sp2
                    y: Theme.sp2
                    width: column.width - 2 * Theme.sp2
                    height: hintText.implicitHeight + 2 * Theme.sp2
                    visible: shell.downloadSummary.restartHint !== undefined && shell.downloadSummary.restartHint !== ""
                    radius: Theme.rMd
                    color: Theme.bgSubtle
                    border.width: 1
                    border.color: Theme.borderDefault
                    Icon {
                        x: Theme.sp3
                        y: Theme.sp2 + 1
                        name: "check"
                        size: 14
                        color: Theme.success
                    }
                    Text {
                        id: hintText
                        x: Theme.sp3 + 20
                        y: Theme.sp2
                        width: parent.width - 2 * Theme.sp3 - 20
                        wrapMode: Text.WordWrap
                        text: shell.downloadSummary.restartHint || ""
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                        font.weight: Font.DemiBold
                    }
                }
                }
                // Network hint after a failed batch: points to the Model checkpoints check.
                Item {
                    width: column.width
                    height: (shell.downloadSummary.networkHint || "") !== "" ? networkHintBox.height + 2 * Theme.sp2 : 0
                    Rectangle {
                        id: networkHintBox
                        objectName: "taskNetworkHint"
                        x: Theme.sp2
                        y: Theme.sp2
                        width: column.width - 2 * Theme.sp2
                        height: networkHintText.implicitHeight + 2 * Theme.sp2
                        visible: (shell.downloadSummary.networkHint || "") !== ""
                        radius: Theme.rMd
                        color: Theme.primarySubtle
                        Text {
                            id: networkHintText
                            x: Theme.sp3
                            y: Theme.sp2
                            width: parent.width - 2 * Theme.sp3
                            wrapMode: Text.WordWrap
                            text: shell.downloadSummary.networkHint || ""
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }
                }
                Item {
                    width: parent.width
                    height: shell.downloadSummary.canRetry === true ? 44 : 0
                    visible: shell.downloadSummary.canRetry === true
                    Button {
                        id: retryButton
                        objectName: "taskRetryButton"
                        anchors.right: parent.right
                        anchors.rightMargin: Theme.sp2
                        anchors.verticalCenter: parent.verticalCenter
                        visible: shell.downloadSummary.canRetry === true
                        variant: "secondary"
                        size: "sm"
                        text: shell.downloadSummary.retryText || qsTr("Retry failed items")
                        onClicked: shell.retryDownloads()
                    }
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

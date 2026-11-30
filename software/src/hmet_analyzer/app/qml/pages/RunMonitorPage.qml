import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components
import "templates"

// Run Monitor page (Q5.5, T2 DashboardPage).
Item {
    id: root

    required property var vm

    // Start-button run loop (checklist 3.2): the done look only follows a finished tracking run.
    // set_tracking_finished sets overall progress to 1; cancel and error leave it below 1.
    property bool _startWasActive: false
    property bool _startDone: false
    Connections {
        target: root.vm
        function onStateChanged() {
            if (root.vm.running) {
                root._startWasActive = true
                root._startDone = false
            } else if (root._startWasActive) {
                root._startWasActive = false
                root._startDone = root.vm.overallProgress >= 1
            }
        }
    }

    DashboardPage {
        anchors.fill: parent
        title: qsTr("Run Monitor")
        subtitle: qsTr("Configure, preflight and watch AOI tracking and mapping runs")

        headerSub: Steps {
            model: [
                qsTr("Run configuration"),
                qsTr("Preflight checklist"),
                qsTr("Run monitor")
            ]
            currentIndex: root.vm.activeStep
        }

        headerActions: [
            Column {
                spacing: 1
                Text { text: qsTr("ACTIVE RUN"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold }
                Text { text: root.vm.activeRunLabel; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsControl; font.weight: Theme.weightSemibold }
            },
            Column {
                spacing: 1
                Text { text: qsTr("TRACKER"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold }
                Text { text: root.vm.trackerName; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsControl; font.weight: Theme.weightSemibold }
            },
            Button {
                text: qsTr("Run history")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.openHistory()
            }
        ]

        // Everything the app is running right now (AOI mapping, Sync, SAM2 ...),
        // not only tracking runs started on this page.
        Card {
            id: activeTasksCard
            width: parent.width
            title: qsTr("Active tasks")
            count: root.vm.activeTaskCount > 0 ? String(root.vm.activeTaskCount) : ""

            TaskCentreList {
                width: parent.width
                model: root.vm.activeTasks
            }
        }

        // Top 2-column grid: Overall progress + Preflight
        RowLayout {
            width: parent.width
            spacing: Theme.sp4

            Card {
                id: progressCard
                Layout.fillWidth: true
                Layout.preferredWidth: 2
                Layout.alignment: Qt.AlignTop

                Column {
                    width: parent.width
                    spacing: Theme.sp3

                    RowLayout {
                        width: parent.width
                        Text {
                            Layout.fillWidth: true
                            text: qsTr("Overall progress")
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsSection
                            font.weight: Font.DemiBold
                        }
                        RunButton {
                            id: startRunButton
                            text: root.vm.running ? qsTr("Cancel") : qsTr("Start run")
                            runningText: qsTr("Cancel")
                            variant: root.vm.running ? "secondary" : "primary"
                            size: "sm"
                            runState: root.vm.running ? "running" : (root._startDone ? "done" : "idle")
                            progress: root.vm.overallProgress
                            onClicked: root.vm.startOrCancel()
                            onCancelRequested: root.vm.startOrCancel()
                        }
                    }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp4

                        ProgressRing {
                            value: root.vm.overallProgress
                            size: 72
                        }

                        Column {
                            Layout.fillWidth: true
                            spacing: Theme.sp2

                            Flow {
                                width: parent.width
                                spacing: Theme.sp1
                                PipelineChip { text: qsTr("Gaze stream"); state: root.vm.preflightPassed ? "done" : "pending" }
                                PipelineChip { text: qsTr("I-VT events"); state: root.vm.preflightPassed ? "done" : "pending" }
                                PipelineChip { text: qsTr("Cutie tracking"); state: root.vm.running ? "running" : (root.vm.overallProgress >= 1 ? "done" : "pending") }
                                PipelineChip { text: qsTr("AOI mapping"); state: root.vm.overallProgress >= 1 ? "done" : "pending" }
                            }

                            Repeater {
                                model: root.vm.recordingProgressRows
                                delegate: RowLayout {
                                    required property var modelData
                                    width: parent.width
                                    spacing: Theme.sp2
                                    Text {
                                        Layout.preferredWidth: 110
                                        text: modelData.name
                                        elide: Text.ElideRight
                                        color: Theme.textPrimary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsLabel
                                    }
                                    ProgressBar {
                                        Layout.fillWidth: true
                                        value: modelData.progress
                                    }
                                    Text {
                                        text: modelData.status
                                        color: Theme.textSecondary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsCaption
                                        font.features: { "tnum": 1 }
                                    }
                                }
                            }
                        }
                    }
                }
            }

            Card {
                id: preflightCard
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.alignment: Qt.AlignTop

                Column {
                    width: parent.width
                    spacing: Theme.sp3

                    RowLayout {
                        width: parent.width
                        Text {
                            Layout.fillWidth: true
                            text: qsTr("Preflight")
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsSection
                            font.weight: Font.DemiBold
                        }
                        Badge {
                            text: root.vm.preflightPassed ? qsTr("Passed") : root.vm.readinessText
                            tone: root.vm.preflightPassed ? "success" : "neutral"
                        }
                    }

                    Checklist {
                        width: parent.width
                        model: root.vm.preflightItems
                    }

                    Button {
                        width: parent.width
                        text: qsTr("Run preflight")
                        variant: "secondary"
                        size: "sm"
                        onClicked: root.vm.runPreflight()
                    }
                }
            }
        }

        // Bottom 2-column grid: Run log + Configuration
        RowLayout {
            width: parent.width
            spacing: Theme.sp4

            Card {
                id: logCard
                Layout.fillWidth: true
                Layout.preferredWidth: 2
                Layout.alignment: Qt.AlignTop

                Column {
                    width: parent.width
                    spacing: Theme.sp2

                    Text {
                        text: qsTr("Run log")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }

                    Rectangle {
                        width: parent.width
                        height: 180
                        radius: Theme.rMd
                        color: Theme.stageBg

                        Flickable {
                            anchors.fill: parent
                            anchors.margins: Theme.sp3
                            clip: true
                            contentWidth: width
                            contentHeight: logLbl.implicitHeight
                            Text {
                                id: logLbl
                                width: parent.width
                                text: root.vm.logText
                                wrapMode: Text.Wrap
                                color: "#E2E8F0"
                                font.family: Theme.fontMono
                                font.pixelSize: Theme.fsCaption
                            }
                        }
                    }
                }
            }

            Card {
                id: configCard
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.alignment: Qt.AlignTop

                Column {
                    width: parent.width
                    spacing: Theme.sp3

                    Text {
                        text: qsTr("Configuration")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }

                    Column {
                        width: parent.width
                        spacing: 4
                        Text { text: qsTr("Tracker"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        Select {
                            width: parent.width
                            model: ["Cutie", "SAM2"]
                            currentIndex: root.vm.trackerIndex
                            onActivated: (idx) => root.vm.setTrackerIndex(idx)
                        }
                    }

                    Column {
                        width: parent.width
                        spacing: 4
                        Text { text: qsTr("Mapping scope"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        Select {
                            width: parent.width
                            model: [qsTr("Full video"), qsTr("Custom range")]
                            currentIndex: root.vm.rangeIndex
                            onActivated: (idx) => root.vm.setRangeIndex(idx)
                        }
                    }

                    Button {
                        id: openReviewButton
                        width: parent.width
                        text: qsTr("Open review")
                        variant: "secondary"
                        enabled: root.vm.canOpenReview
                        blocked: root.vm.reviewBlocked
                        onClicked: root.vm.openReview()
                    }
                }
            }
        }
    }

    // Onboarding tour anchors (app/viewmodels/guide/run_monitor.py).
    GuideTarget { key: "runMonitor.config"; target: configCard }
    GuideTarget { key: "runMonitor.preflight"; target: preflightCard }
    GuideTarget { key: "runMonitor.start"; target: startRunButton }
    GuideTarget { key: "runMonitor.progress"; target: progressCard }
    GuideTarget { key: "runMonitor.tasks"; target: activeTasksCard }
    GuideTarget { key: "runMonitor.log"; target: logCard }
    GuideTarget { key: "runMonitor.openReview"; target: openReviewButton }

    GuardHint {
        vm: root.vm
        target: progressCard
    }
}

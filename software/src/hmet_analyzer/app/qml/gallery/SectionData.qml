import QtQuick
import Theme
import components

// Progress and data components (mirrors components.html sections 1 (Run), 5 and 7 (task rows)).
Column {
    id: section
    width: parent ? parent.width : 1200
    spacing: Theme.sp6

    component Caption: Text {
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsCaption
        color: Theme.textMuted
    }

    component Group: Column {
        property string title: ""
        spacing: Theme.sp2
        Text {
            text: parent.title
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Font.DemiBold
            color: Theme.textSecondary
        }
    }

    property int pipeStage: 2
    property int ringDemo: 42
    property real demoValue: 0

    // --- Run button (D1) -------------------------------------------------
    Group {
        title: qsTr("Run button · idle, running, done, error (D1)")
        Flow {
            width: section.width
            spacing: Theme.sp6
            Column {
                spacing: Theme.sp1
                RunButton { width: 240; runState: "idle"; text: qsTr("Run detection") }
                Caption { text: qsTr("idle") }
            }
            Column {
                spacing: Theme.sp1
                RunButton { width: 240; runState: "running"; progress: 0.42 }
                Caption { text: qsTr("running 42% · fill grows inside") }
            }
            Column {
                spacing: Theme.sp1
                RunButton { width: 240; runState: "done"; holdDone: true; doneText: qsTr("Done") }
                Caption { text: qsTr("done · green, check draws on") }
            }
            Column {
                spacing: Theme.sp1
                RunButton { width: 240; runState: "error"; holdDone: true }
                Caption { text: qsTr("error · red flash, shake") }
            }
            Column {
                spacing: Theme.sp1
                RunButton {
                    id: liveRun
                    width: 240
                    runState: "idle"
                    progress: section.demoValue
                    onClicked: {
                        section.demoValue = 0
                        liveRun.runState = "running"
                        demoTimer.start()
                    }
                    onCancelRequested: { demoTimer.stop(); liveRun.runState = "idle" }
                }
                Caption { text: qsTr("live demo · click to run 0→100 %") }
            }
        }
        Timer {
            id: demoTimer
            interval: 40
            repeat: true
            onTriggered: {
                section.demoValue = Math.min(1, section.demoValue + 0.02)
                if (section.demoValue >= 1) {
                    demoTimer.stop()
                    liveRun.runState = "done"
                }
            }
        }
    }

    // --- Progress bar (D2, D3) -------------------------------------------
    Group {
        title: qsTr("Progress bar · value, tone, indeterminate (D2, D3)")
        Column {
            width: Math.min(section.width, 420)
            spacing: Theme.sp3
            Repeater {
                model: [
                    { label: "Tracking · sub1 · 0%", value: 0, tone: "primary", indet: false },
                    { label: "Tracking · sub1 · 42%", value: 0.42, tone: "primary", indet: false },
                    { label: "Tracking · SYNC-4 · 100% Done", value: 1, tone: "success", indet: false },
                    { label: "Tracking · sub2 · failed at 60%", value: 0.6, tone: "danger", indet: false },
                    { label: "Scanning folder · indeterminate", value: 0, tone: "primary", indet: true }
                ]
                delegate: Column {
                    required property var modelData
                    width: parent.width
                    spacing: 6
                    Caption { text: modelData.label }
                    ProgressBar {
                        width: parent.width
                        value: modelData.value
                        tone: modelData.tone
                        indeterminate: modelData.indet
                    }
                }
            }
        }
    }

    // --- Progress ring (D5) ----------------------------------------------
    Group {
        title: qsTr("Progress ring · value easing (D5)")
        Row {
            spacing: Theme.sp6
            ProgressRing {
                id: ring
                value: section.ringDemo / 100
                caption: qsTr("tracking")
            }
            Column {
                spacing: Theme.sp2
                Button {
                    variant: "secondary"
                    size: "sm"
                    text: qsTr("Advance value")
                    onClicked: section.ringDemo = (section.ringDemo + 17) % 101
                }
                Caption { text: qsTr("%1 %").arg(section.ringDemo) }
            }
        }
    }

    // --- Steps ----------------------------------------------------------
    Group {
        title: qsTr("Steps · done, current, pending")
        Steps {
            model: [qsTr("Configuration"), qsTr("Preflight"), qsTr("Run monitor"), qsTr("Review")]
            currentIndex: 2
            doneCount: 2
        }
    }

    // --- Checklist ------------------------------------------------------
    Group {
        title: qsTr("Checklist · all states")
        Checklist {
            width: Math.min(section.width, 460)
            model: [
                { text: qsTr("Gaze stream metadata"), detail: qsTr("passed"), state: "passed" },
                { text: qsTr("Tracking model load"), detail: qsTr("running"), state: "running" },
                { text: qsTr("Mask export"), detail: qsTr("failed · disk full"), state: "failed" },
                { text: qsTr("Frame rate"), detail: qsTr("warning · 24 fps"), state: "warning" },
                { text: qsTr("Write results"), detail: qsTr("pending"), state: "pending" }
            ]
        }
    }

    // --- Pipeline chips (D4) --------------------------------------------
    Group {
        title: qsTr("Pipeline chips · Run Monitor (D4)")
        Row {
            spacing: Theme.sp2
            Repeater {
                model: [qsTr("Gaze stream"), qsTr("I-VT events"), qsTr("Cutie tracking"), qsTr("AOI mapping"), qsTr("Write results")]
                delegate: PipelineChip {
                    required property var modelData
                    required property int index
                    text: modelData
                    showConnector: index < 4
                    stepState: index < section.pipeStage ? "done"
                               : index === section.pipeStage ? "running" : "pending"
                }
            }
        }
        Row {
            spacing: Theme.sp2
            Button {
                variant: "secondary"
                size: "sm"
                text: qsTr("Advance step")
                onClicked: section.pipeStage = (section.pipeStage + 1) % 6
            }
            Caption {
                text: qsTr("stage %1 of 5").arg(Math.min(section.pipeStage, 5))
            }
        }
    }

    // --- Task centre (D10) ----------------------------------------------
    Group {
        title: qsTr("Task centre · running, queued, failed, done (D10)")
        TaskCentre {
            id: taskCentre
            footerText: qsTr("Autosave · GPU")
            model: [
                { title: qsTr("Track sub1 · Cutie"), detail: qsTr("304 / 490 frames · 11.8 fps"), state: "running", progress: 0.62 },
                { title: qsTr("Map AOIs · sub2"), detail: qsTr("Queued · waits for tracking"), state: "queued", progress: 0 },
                { title: qsTr("Export · SYNC-4 CSV"), detail: qsTr("Disk full in results folder"), state: "failed", progress: 0 },
                { title: qsTr("Load gaze · pilot-01"), detail: qsTr("Finished"), state: "done", progress: 1 }
            ]
            onRetryRequested: (index) => console.log("retry", index)
            onOpenRunMonitorRequested: console.log("open run monitor")
        }
    }

    // --- Table ----------------------------------------------------------
    Group {
        title: qsTr("Table · sortable header, selectable rows")
        Table {
            width: Math.min(section.width, 760)
            height: 36 + 5 * 40 + 1
            model: galleryTableModel
            columnWidths: [240, 160, 160]
            sortColumn: 2
            sortOrder: Qt.DescendingOrder
            onSortRequested: (column) => galleryTableModel.sort(column, sortOrder)
        }
    }

    // --- Record list ----------------------------------------------------
    Group {
        title: qsTr("Record list · single select and multi-select")
        Row {
            spacing: Theme.sp6
            RecordList {
                id: recordsSingle
                width: Theme.recordsW
                height: 240
                model: [
                    { name: "SYNC-4", line: qsTr("Gaze ready · 3 AOIs · 491 frames"), status: "done" },
                    { name: "sub1", line: qsTr("Tracking 304 / 490 frames"), status: "running" },
                    { name: "sub2", line: qsTr("Mapped · 2 warnings"), status: "attention" }
                ]
                currentIndex: 2
            }
            RecordList {
                id: recordsMulti
                width: Theme.recordsW
                height: 240
                multiSelect: true
                checkedIndexes: [1, 2]
                currentIndex: 2
                model: [
                    { name: "SYNC-4", line: qsTr("multi-select off"), status: "none" },
                    { name: "sub1", line: qsTr("multi-select checked"), status: "ready" },
                    { name: "sub2", line: qsTr("checked and selected"), status: "error" }
                ]
            }
        }
    }

    // --- KPI cards ------------------------------------------------------
    Group {
        title: qsTr("KPI cards")
        Flow {
            width: section.width
            spacing: Theme.sp4
            KpiCard {
                width: 240
                label: qsTr("Fixations")
                icon: "eye"
                value: "412"
                unit: qsTr("in SYNC-4")
                delta: qsTr("+12.4% vs last run")
                deltaTone: "up"
            }
            KpiCard {
                width: 240
                label: qsTr("Mean fixation")
                icon: "clock"
                iconTone: "warning"
                value: "248"
                unit: "ms"
                delta: qsTr("−4.1% vs last run")
                deltaTone: "down"
            }
            KpiCard {
                width: 240
                label: qsTr("Events ready")
                icon: "pulse"
                iconTone: "success"
                value: "1"
                unit: qsTr("/ 3")
                delta: qsTr("No change")
                deltaTone: "neutral"
            }
            KpiCard {
                width: 240
                label: qsTr("AOI hits")
                icon: "layers"
                iconTone: "neutral"
                loading: true
            }
        }
    }

    // --- Check mark -----------------------------------------------------
    Group {
        title: qsTr("Check mark (draw-on)")
        Row {
            spacing: Theme.sp4
            CheckMark {
                id: checkDemo
                width: 28
                height: 28
                lineWidth: 3
                drawn: true
            }
            Button {
                variant: "secondary"
                size: "sm"
                text: qsTr("Toggle draw")
                onClicked: checkDemo.drawn = !checkDemo.drawn
            }
        }
    }
}

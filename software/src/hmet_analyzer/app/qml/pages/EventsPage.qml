import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components
import "templates"

// Events page (Q5.1, T1 WorkbenchPage).
Item {
    id: root

    required property var vm

    function formatSeconds(sec) {
        const s = Math.max(0, Number(sec) || 0)
        const m = Math.floor(s / 60)
        const rem = s - m * 60
        const whole = Math.floor(rem)
        const ms = Math.round((rem - whole) * 1000)
        const mm = m < 10 ? "0" + m : String(m)
        const ss = whole < 10 ? "0" + whole : String(whole)
        const mmm = ms < 10 ? "00" + ms : (ms < 100 ? "0" + ms : String(ms))
        return mm + ":" + ss + "." + mmm
    }

    function indexOfOption(opts, val) {
        if (!opts) return -1
        for (let i = 0; i < opts.length; i++) {
            if (String(opts[i].value) === String(val)) return i
        }
        return -1
    }

    // Preprocessing method entries for a Select: unavailable methods stay visible but disabled,
    // with the Core's reason appended to the label.
    function preprocessingOptions(methods) {
        if (!methods) return []
        const out = []
        for (let i = 0; i < methods.length; i++) {
            const m = methods[i]
            out.push({
                text: m.available ? m.text : qsTr("%1 (%2)").arg(m.text).arg(m.reason !== "" ? m.reason : qsTr("unavailable")),
                disabled: !m.available
            })
        }
        return out
    }

    function indexOfMethod(methods, methodId) {
        if (!methods) return -1
        for (let i = 0; i < methods.length; i++) {
            if (String(methods[i].value) === String(methodId)) return i
        }
        return -1
    }

    // Applying a value rebuilds the parameter fields, so the field being edited
    // gets the focus back. Keys are "stage/name".
    property string focusedParam: ""
    property string restoreParam: ""

    function commitParam() {
        root.restoreParam = root.focusedParam
        root.vm.commitPreprocessingParam()
        root.restoreParam = ""
    }

    Shortcut { sequence: "Space"; enabled: root.vm.pageVisible; onActivated: root.vm.togglePlayPause() }
    Shortcut { sequence: "Left"; enabled: root.vm.pageVisible; onActivated: root.vm.stepFrames(-1) }
    Shortcut { sequence: "Right"; enabled: root.vm.pageVisible; onActivated: root.vm.stepFrames(1) }

    WorkbenchPage {
        id: wb
        anchors.fill: parent
        title: qsTr("Events")
        subtitle: qsTr("Detect fixations, saccades and blinks from gaze data")

        headerActions: [
            Row {
                id: kpiRow
                anchors.verticalCenter: parent ? parent.verticalCenter : undefined
                spacing: Theme.sp4
                Column {
                    spacing: 1
                    Text { text: qsTr("FIXATIONS"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold }
                    Text { text: String(root.vm.fixationCount); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsControl; font.weight: Theme.weightSemibold; font.features: { "tnum": 1 } }
                }
                Column {
                    spacing: 1
                    Text { text: qsTr("SACCADES"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold }
                    Text { text: String(root.vm.saccadeCount); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsControl; font.weight: Theme.weightSemibold; font.features: { "tnum": 1 } }
                }
                Column {
                    spacing: 1
                    Text { text: qsTr("BLINKS"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold }
                    Text { text: String(root.vm.blinkCount); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsControl; font.weight: Theme.weightSemibold; font.features: { "tnum": 1 } }
                }
            },
            Button {
                text: qsTr("Next: Sync →")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.continueToSync()
            }
        ]

        records: RecordList {
            id: recordList
            anchors.fill: parent
            model: root.vm.recordings
            currentIndex: root.vm.selectedRecordingIndex
            multiSelect: true
            checkedIndexes: root.vm.checkedIndexes
            onActivated: (idx) => root.vm.activateRecording(idx)
            onCheckedChanged: {
                root.vm.setCheckedIndexes(checkedIndexes)
                // Clicking replaces the binding; rows can be reordered by a refresh.
                checkedIndexes = Qt.binding(() => root.vm.checkedIndexes)
            }
        }

        stage: ColumnLayout {
            anchors.fill: parent
            spacing: Theme.sp3

            // Stage toolbar
            Flow {
                Layout.fillWidth: true
                spacing: Theme.sp2

                Select {
                    width: 220
                    model: root.vm.visualEventRunOptions
                    currentIndex: root.indexOfOption(root.vm.visualEventRunOptions, root.vm.selectedVisualRunId)
                    placeholderText: qsTr("Event run")
                    onActivated: (idx) => {
                        const opts = root.vm.visualEventRunOptions
                        if (idx >= 0 && idx < opts.length)
                            root.vm.selectVisualRun(opts[idx].value)
                    }
                }

                Button {
                    text: qsTr("Manage versions…")
                    icon: "folder"
                    variant: "secondary"
                    size: "md"
                    onClicked: root.vm.manageVersions()
                }

                Chip {
                    text: qsTr("Gaze")
                    icon: "target"
                    checked: root.vm.showGaze
                    onToggled: root.vm.toggleGaze()
                }

                Chip {
                    text: qsTr("Gaze trail")
                    checked: root.vm.showGazeTrail
                    onToggled: root.vm.toggleGazeTrail()
                }
            }

            // Video + Transport
            VideoStage {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 240
                overlayLabel: root.vm.overlayLabel
                overlayMeta: root.vm.overlayMeta
                frameSize: videoFrame.hasFrame ? videoFrame.frameSize : Qt.size(16, 9)

                content: VideoFrameItem {
                    id: videoFrame
                    anchors.fill: parent
                    Component.onCompleted: root.vm.attach_video_item(videoFrame)
                }
            }

            Transport {
                Layout.fillWidth: true
                playing: root.vm.playing
                enabled: root.vm.canPlay
                speedIndex: root.vm.speedIndex
                position: root.vm.durationSeconds > 0 ? Math.max(0, Math.min(1, root.vm.currentTimeSeconds / root.vm.durationSeconds)) : 0
                currentTimeText: root.formatSeconds(root.vm.currentTimeSeconds)
                endTimeText: root.formatSeconds(root.vm.durationSeconds)
                frameText: qsTr("Frame %1").arg(root.vm.currentFrame)
                onPlayToggled: root.vm.togglePlayPause()
                onStepRequested: (delta) => root.vm.stepFrames(delta)
                onSeekRequested: (pos) => root.vm.seekSeconds(pos * root.vm.durationSeconds)
                onSpeedChanged: (idx) => {
                    const rates = [0.5, 1.0, 2.0]
                    if (idx >= 0 && idx < rates.length)
                        root.vm.setPlaybackRate(rates[idx])
                }
            }

            Timeline {
                Layout.fillWidth: true
                lanes: root.vm.timelineLanes
                duration: root.vm.durationSeconds
                position: root.vm.currentTimeSeconds
                defaultSpan: 6
                onSeekRequested: (seconds) => root.vm.seekSeconds(seconds)
            }
        }

        // Top: the last result, its charts filling the room. Bottom (inspectorControls):
        // the event source and detector settings.
        inspector: [
            Column {
                id: resultSection
                width: parent ? parent.width : 288
                spacing: Theme.sp3
                // The two charts share the room above the settings; on a short window they
                // shrink (down to 96 and 110 px) before the settings are pushed out of view.
                readonly property real chartExtra: wb.inspectorTopRoom
                    - (implicitHeight - durationChart.height - mainSequenceChartItem.height + 150 + 170)

                RowLayout {
                    width: parent.width
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("Last result")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                    Badge {
                        text: root.vm.taskStatusText
                        tone: root.vm.taskTone
                    }
                }

                Text {
                    objectName: "preprocessingResult"
                    visible: text !== ""
                    width: parent.width
                    text: root.vm.preprocessingResult
                    wrapMode: Text.WordWrap
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }

                Column {
                    id: durationBlock
                    width: parent.width
                    spacing: 4

                    RowLayout {
                        width: parent.width
                        Text { Layout.fillWidth: true; text: qsTr("Fixation duration"); elide: Text.ElideRight; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Font.DemiBold }
                        Text {
                            text: root.vm.fixationChart.total > 0
                                  ? qsTr("··· Median %1   - - Mean %2 ms").arg(root.vm.medianFixMs).arg(root.vm.meanFixMs)
                                  : ""
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: 11
                            font.features: { "tnum": 1 }
                        }
                    }

                    DurationHistogramItem {
                        id: durationChart
                        objectName: "fixationDurationChart"
                        width: parent.width
                        height: Math.max(96, 150 + Math.round(resultSection.chartExtra / 2))
                        chart: root.vm.fixationChart
                        emptyText: qsTr("No fixation durations")
                        fontFamily: Theme.fontFamily
                        textColor: Theme.textMuted
                        gridColor: Theme.borderDefault
                        seriesColor: Theme.dataFixation
                        accentColor: Theme.textSecondary
                    }

                    Text {
                        visible: root.vm.fixationChart.total > 0
                        width: parent.width
                        text: qsTr("Cleaned ±3 SD · %1 of %2 fixations")
                              .arg(root.vm.fixationChart.shown)
                              .arg(root.vm.fixationChart.total)
                        elide: Text.ElideRight
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: 11
                    }
                }

                Column {
                    id: mainSequenceBlock
                    width: parent.width
                    spacing: 4

                    RowLayout {
                        width: parent.width
                        Text { Layout.fillWidth: true; text: qsTr("Saccade main sequence"); elide: Text.ElideRight; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Font.DemiBold }
                        Text {
                            visible: root.vm.mainSequenceChart.curve.length > 0
                            text: qsTr("━ Fit")
                            color: Theme.primary
                            font.family: Theme.fontFamily
                            font.pixelSize: 11
                        }
                    }

                    MainSequenceItem {
                        id: mainSequenceChartItem
                        objectName: "mainSequenceChart"
                        width: parent.width
                        height: Math.max(110, 170 + Math.round(resultSection.chartExtra / 2))
                        chart: root.vm.mainSequenceChart
                        emptyText: qsTr("No amplitude and velocity data")
                        fontFamily: Theme.fontFamily
                        textColor: Theme.textMuted
                        gridColor: Theme.borderDefault
                        seriesColor: Theme.dataSaccade
                        accentColor: Theme.primary
                    }

                    Text {
                        visible: root.vm.mainSequenceChart.total > 0
                        width: parent.width
                        text: qsTr("Cleaned ±3 SD (log) · %1 of %2 saccades")
                              .arg(root.vm.mainSequenceChart.shown)
                              .arg(root.vm.mainSequenceChart.total)
                        elide: Text.ElideRight
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: 11
                    }
                }
            }
        ]

        inspectorControls: [
            Column {
                width: parent ? parent.width : 288
                spacing: wb.controlSpacing

                Text {
                    text: qsTr("Event source")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Font.DemiBold
                }

                Segmented {
                    id: sourceSegmented
                    width: parent.width
                    size: "sm"
                    model: [qsTr("Device native"), qsTr("Recompute")]
                    currentIndex: root.vm.sourceModeIndex
                    onActivated: (idx) => root.vm.setSourceModeIndex(idx)
                }

                Column {
                    id: detectorBlock
                    visible: root.vm.sourceModeIndex === 1
                    width: parent.width
                    spacing: wb.controlLabelGap

                    Text {
                        text: qsTr("Detector")
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                    Select {
                        width: parent.width
                        size: "sm"
                        model: root.vm.detectorOptions
                        currentIndex: root.indexOfOption(root.vm.detectorOptions, root.vm.selectedDetectorId)
                        onActivated: (idx) => {
                            const opts = root.vm.detectorOptions
                            if (idx >= 0 && idx < opts.length)
                                root.vm.selectDetector(opts[idx].value)
                        }
                    }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp2
                        Column {
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1
                            spacing: wb.controlLabelGap
                            Text { text: qsTr("Velocity threshold"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                            Stepper {
                                id: velocityStepper
                                objectName: "velocityStepper"
                                width: parent.width
                                size: "sm"
                                from: root.vm.velocityMinimum
                                to: root.vm.velocityMaximum
                                stepSize: root.vm.velocityStep
                                suffix: " " + root.vm.velocityUnit
                                onValueModified: (v) => root.vm.setVelocityThreshold(v)
                            }
                            // Stepper writes its own value, which would end a plain binding
                            // and keep the old detector's number after a switch.
                            Binding {
                                target: velocityStepper
                                property: "value"
                                value: root.vm.velocityThreshold
                            }
                        }
                        Column {
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1
                            spacing: wb.controlLabelGap
                            Text { text: qsTr("Min fixation"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                            Stepper {
                                width: parent.width
                                size: "sm"
                                from: 10
                                to: 1000
                                stepSize: 10
                                suffix: " ms"
                                value: root.vm.minFixationMs
                                onValueModified: (v) => root.vm.setMinFixationMs(v)
                            }
                        }
                    }
                }

                CollapsibleSection {
                    id: preprocessingSection
                    // Device-native events never go through preprocessing.
                    visible: root.vm.sourceModeIndex === 1
                    width: parent.width
                    title: qsTr("Preprocessing")
                    hint: qsTr("validity · smoothing · gaps")
                    expanded: false

                    // What will actually run, built by the view model from the Core method catalogue.
                    Text {
                        width: parent.width
                        text: root.vm.preprocessingSummary
                        wrapMode: Text.WordWrap
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                        font.weight: Font.Medium
                    }

                    Text {
                        visible: !root.vm.preprocessingEditable
                        width: parent.width
                        text: qsTr("Method list unavailable; showing the current settings read-only.")
                        wrapMode: Text.WordWrap
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }

                    Repeater {
                        model: root.vm.preprocessingStages

                        delegate: Column {
                            id: stageCol
                            required property var modelData
                            width: parent.width
                            spacing: Theme.sp2

                            readonly property var methodOptions: root.preprocessingOptions(modelData.methods)
                            readonly property int methodIndex: root.indexOfMethod(modelData.methods, modelData.methodId)

                            Text {
                                visible: !stageCol.modelData.toggleable
                                width: parent.width
                                text: stageCol.modelData.title
                                elide: Text.ElideRight
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                                font.weight: Font.DemiBold
                            }

                            Switch {
                                visible: stageCol.modelData.toggleable
                                text: stageCol.modelData.title
                                checked: stageCol.modelData.enabled
                                enabled: root.vm.preprocessingEditable
                                onToggled: (on) => root.vm.setPreprocessingEnabled(stageCol.modelData.stage, on)
                            }

                            Select {
                                // The validity stage has one built-in method; plugins may add more.
                                visible: stageCol.modelData.toggleable || stageCol.methodOptions.length > 1
                                width: parent.width
                                enabled: root.vm.preprocessingEditable && stageCol.methodOptions.length > 0
                                model: stageCol.methodOptions
                                currentIndex: stageCol.methodIndex
                                placeholderText: qsTr("Method")
                                onActivated: (idx) => {
                                    const opts = stageCol.modelData.methods
                                    if (idx >= 0 && idx < opts.length)
                                        root.vm.setPreprocessingMethod(stageCol.modelData.stage, opts[idx].value)
                                }
                            }

                            Text {
                                visible: text !== ""
                                width: parent.width
                                text: stageCol.modelData.description
                                wrapMode: Text.WordWrap
                                opacity: stageCol.modelData.enabled ? 1 : 0.5
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                            }

                            Repeater {
                                model: stageCol.modelData.options

                                delegate: Switch {
                                    required property var modelData
                                    objectName: "preprocessingOption_" + modelData.name
                                    text: modelData.text
                                    checked: modelData.checked
                                    enabled: root.vm.preprocessingEditable
                                    onToggled: (on) => root.vm.setPreprocessingOption(modelData.name, on)
                                }
                            }

                            Repeater {
                                model: stageCol.modelData.params

                                delegate: Column {
                                    id: paramCol
                                    required property var modelData
                                    width: stageCol.width
                                    spacing: 4
                                    // Parameters of a stage that is switched off are shown but dimmed.
                                    opacity: stageCol.modelData.enabled ? 1 : 0.5

                                    Text {
                                        width: parent.width
                                        elide: Text.ElideRight
                                        text: (paramCol.modelData.unit !== ""
                                               ? qsTr("%1 (%2)").arg(paramCol.modelData.label).arg(paramCol.modelData.unit)
                                               : paramCol.modelData.label)
                                              + (paramCol.modelData.range !== "" ? " · " + paramCol.modelData.range : "")
                                        color: Theme.textSecondary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsCaption
                                    }

                                    Input {
                                        id: paramInput
                                        width: parent.width
                                        enabled: root.vm.preprocessingEditable
                                        objectName: "preprocessingParam_" + paramCol.modelData.name
                                        text: paramCol.modelData.text
                                        placeholderText: paramCol.modelData.required ? qsTr("required") : ""
                                        errorText: paramCol.modelData.error

                                        // Buttons do not take the focus when clicked, so every
                                        // edit is passed on and applied before the next action.
                                        onEdited: (typed) => root.vm.draftPreprocessingParam(
                                            stageCol.modelData.stage, paramCol.modelData.name, typed)
                                        readonly property string key: stageCol.modelData.stage + "/" + paramCol.modelData.name
                                        onAccepted: root.commitParam()
                                        onFocusedChanged: {
                                            if (focused) {
                                                root.focusedParam = key
                                            } else {
                                                if (root.focusedParam === key)
                                                    root.focusedParam = ""
                                                // Later: the next field has the focus by then.
                                                Qt.callLater(root.commitParam)
                                            }
                                        }
                                        Component.onCompleted: if (root.restoreParam === key) focusField()
                                    }

                                    Text {
                                        visible: text !== "" && paramCol.modelData.error === ""
                                        width: parent.width
                                        text: paramCol.modelData.description
                                        wrapMode: Text.WordWrap
                                        color: Theme.textMuted
                                        font.family: Theme.fontFamily
                                        font.pixelSize: 11
                                    }
                                }
                            }
                        }
                    }
                }
            }
        ]

        inspectorFooter: Item {
            y: Theme.sp2
            width: wb.inspectorWidth - 1
            height: footerCol.implicitHeight
            Column {
                id: footerCol
                x: Theme.sp4
                width: parent.width - 2 * Theme.sp4
                spacing: Theme.sp2

                Text {
                    width: parent.width
                    objectName: "eventsStatusText"
                    text: root.vm.error !== "" ? root.vm.error
                          : (root.vm.taskCancelling ? root.vm.taskStatusText
                          : root.vm.taskRunning ? qsTr("Detecting events…")
                                                 : qsTr("Settings are checked when detection starts"))
                    wrapMode: Text.WordWrap
                    maximumLineCount: 4
                    elide: Text.ElideRight
                    color: root.vm.error !== "" ? Theme.danger : Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }

                RunButton {
                    id: detectButton
                    width: parent.width
                    size: "md"
                    text: root.vm.taskRunning
                          ? qsTr("Cancel detection")
                          : (root.vm.checkedIndexes.length > 0
                             ? qsTr("Detect events · %1 recording(s)").arg(root.vm.checkedIndexes.length)
                             : qsTr("Detect events"))
                    runningText: root.vm.taskCancelling ? root.vm.taskStatusText : qsTr("Cancel detection · %1%")
                    enabled: !root.vm.taskCancelling
                    variant: root.vm.taskRunning ? "secondary" : "primary"
                    runState: root.vm.taskRunning ? "running" : "idle"
                    progress: root.vm.taskProgress
                    onClicked: root.vm.runDetection()
                    onCancelRequested: root.vm.runDetection()
                }
            }
        }
    }

    // Workflow guard hints: frames what has to be done first (vm.guardKey).
    GuardHint {
        vm: root.vm
        recordList: root.vm.guardKey === "select_records" ? recordList : null
    }

    // Onboarding tour anchors (app/viewmodels/guide/events.py).
    GuideTarget { key: "events.recordList"; target: recordList }
    GuideTarget { key: "events.source"; target: sourceSegmented }
    GuideTarget { key: "events.detector"; target: detectorBlock }
    GuideTarget { key: "events.preprocessing"; target: preprocessingSection }
    GuideTarget { key: "events.run"; target: detectButton }
    GuideTarget { key: "events.kpis"; target: kpiRow }
    GuideTarget { key: "events.durationChart"; target: durationBlock }
    GuideTarget { key: "events.mainSequence"; target: mainSequenceBlock }
}

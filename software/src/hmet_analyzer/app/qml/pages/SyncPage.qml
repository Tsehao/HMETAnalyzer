import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components
import "templates"

// Sync page (Q5.2, T1 WorkbenchPage).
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

    Shortcut { sequence: "Space"; enabled: root.vm.pageVisible; onActivated: root.vm.togglePlayPause() }

    // Guard hint action "Choose video…" (SyncViewModel._guard_action).
    Connections {
        target: root.vm
        function onGuardLocalAction(name) {
            if (name === "choose-external-video")
                root.vm.chooseExternalVideo()
        }
    }
    Shortcut { sequence: "Left"; enabled: root.vm.pageVisible; onActivated: root.vm.stepFrames(-1) }
    Shortcut { sequence: "Right"; enabled: root.vm.pageVisible; onActivated: root.vm.stepFrames(1) }

    WorkbenchPage {
        id: wb
        anchors.fill: parent
        title: qsTr("Sync")
        subtitle: qsTr("Align the external camera with the scene video and transfer gaze into it")

        headerActions: [
            Row {
                id: offsetReadout
                anchors.verticalCenter: parent ? parent.verticalCenter : undefined
                spacing: Theme.sp4
                Column {
                    spacing: 1
                    Text { text: qsTr("TIME OFFSET"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold }
                    Text { text: root.vm.timeOffsetText; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsControl; font.weight: Theme.weightSemibold; font.features: { "tnum": 1 } }
                }
                Column {
                    spacing: 1
                    Text { text: qsTr("GAZE TRANSFER"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold }
                    Text { text: root.vm.gazeTransferStateText; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsControl; font.weight: Theme.weightSemibold }
                }
            },
            Button {
                text: qsTr("Refresh")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.refreshSubjects()
            },
            Button {
                text: qsTr("Manage versions…")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.manageVersions()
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

                Chip {
                    text: qsTr("Gaze")
                    icon: "target"
                    checked: root.vm.showGaze
                    onToggled: root.vm.toggleGaze()
                }
                Chip {
                    text: qsTr("Trail")
                    checked: root.vm.showGazeTrail
                    onToggled: root.vm.toggleGazeTrail()
                }
            }

            // Dual video stage side by side
            RowLayout {
                id: videoRow
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 240
                spacing: Theme.sp3

                // Each pane has its own controls; they move only that video, so two
                // frames can be lined up by hand before or without an alignment run.
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.preferredWidth: 1
                    spacing: Theme.sp1

                    VideoStage {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        overlayLabel: qsTr("Scene camera")
                        overlaySwatch: "#FFFFFF"
                        frameSize: sceneFrame.hasFrame ? sceneFrame.frameSize : Qt.size(16, 9)

                        content: VideoFrameItem {
                            id: sceneFrame
                            anchors.fill: parent
                            Component.onCompleted: root.vm.attach_scene_video_item(sceneFrame)
                        }
                    }

                    VideoPaneControls {
                        id: sceneControls
                        Layout.fillWidth: true
                        enabled: root.vm.canPlay
                        playing: root.vm.scenePlaying
                        position: root.vm.scenePosition
                        frame: root.vm.currentFrame
                        totalFrames: root.vm.sceneTotalFrames
                        playTooltip: qsTr("Play the scene video only")
                        onPlayToggled: root.vm.toggleScenePlay()
                        onStepRequested: (delta) => root.vm.stepSceneFrames(delta)
                        onSeekRequested: (pos) => root.vm.seekScenePosition(pos)
                    }
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.preferredWidth: 1
                    spacing: Theme.sp1

                    VideoStage {
                        id: externalPane
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        overlayLabel: qsTr("External camera")
                        overlaySwatch: Theme.success
                        frameSize: extFrame.hasFrame ? extFrame.frameSize : Qt.size(16, 9)

                        content: VideoFrameItem {
                            id: extFrame
                            anchors.fill: parent
                            Component.onCompleted: root.vm.attach_external_video_item(extFrame)
                        }

                        // No external video found: pick the file by hand.
                        Rectangle {
                            visible: externalPicker.visible
                            anchors.fill: parent
                            radius: parent.radius
                            color: Theme.stageBg
                        }
                        Column {
                            id: externalPicker
                            visible: root.vm.externalPickerVisible
                            anchors.centerIn: parent
                            width: Math.min(parent.width - 2 * Theme.sp6, 300)
                            spacing: Theme.sp3

                            Icon {
                                anchors.horizontalCenter: parent.horizontalCenter
                                name: root.vm.externalLinkState === "missing" ? "alert" : "film"
                                size: 28
                                color: Qt.rgba(1, 1, 1, 0.55)
                            }
                            Text {
                                width: parent.width
                                horizontalAlignment: Text.AlignHCenter
                                wrapMode: Text.WordWrap
                                text: root.vm.externalLinkState === "missing"
                                      ? qsTr("The chosen video %1 can no longer be found").arg(root.vm.externalLinkedName)
                                      : qsTr("No external camera video found")
                                color: Qt.rgba(1, 1, 1, 0.92)
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                                font.weight: Theme.weightSemibold
                            }
                            Text {
                                width: parent.width
                                horizontalAlignment: Text.AlignHCenter
                                wrapMode: Text.WordWrap
                                text: qsTr("Choose this recording's external video file. The recording keeps its location, so you only do this once.")
                                color: Qt.rgba(1, 1, 1, 0.62)
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                            }
                            Row {
                                anchors.horizontalCenter: parent.horizontalCenter
                                spacing: Theme.sp2
                                Button {
                                    text: root.vm.externalLinkState === "missing" ? qsTr("Choose again…") : qsTr("Import external video…")
                                    icon: "import"
                                    variant: "inverse"
                                    size: "sm"
                                    enabled: !root.vm.externalLinkBusy
                                    onClicked: root.vm.chooseExternalVideo()
                                }
                                Button {
                                    visible: root.vm.externalLinkState === "missing"
                                    text: qsTr("Remove link")
                                    variant: "inverse"
                                    size: "sm"
                                    enabled: !root.vm.externalLinkBusy
                                    onClicked: root.vm.removeExternalVideo()
                                }
                            }
                        }

                        // A video chosen by hand can be swapped or removed.
                        Row {
                            visible: root.vm.externalReady && root.vm.externalLinkState === "linked"
                            anchors.right: parent.right
                            anchors.bottom: parent.bottom
                            anchors.margins: 12
                            spacing: 6

                            Repeater {
                                model: [
                                    { key: "change", icon: "refresh", text: qsTr("Change video") },
                                    { key: "remove", icon: "x", text: qsTr("Remove link") }
                                ]
                                delegate: Rectangle {
                                    id: linkPill
                                    required property var modelData
                                    height: 26
                                    radius: height / 2
                                    width: pillRow.implicitWidth + 20
                                    opacity: root.vm.externalLinkBusy ? 0.5 : 1
                                    color: pillHover.hovered && !root.vm.externalLinkBusy
                                           ? Qt.rgba(11 / 255, 15 / 255, 20 / 255, 0.85)
                                           : Qt.rgba(11 / 255, 15 / 255, 20 / 255, 0.6)
                                    Row {
                                        id: pillRow
                                        anchors.centerIn: parent
                                        spacing: 5
                                        Icon {
                                            anchors.verticalCenter: parent.verticalCenter
                                            name: linkPill.modelData.icon
                                            size: 12
                                            color: "#FFFFFF"
                                        }
                                        Text {
                                            anchors.verticalCenter: parent.verticalCenter
                                            text: linkPill.modelData.text
                                            color: "#FFFFFF"
                                            font.family: Theme.fontFamily
                                            font.pixelSize: Theme.fsCaption
                                            font.weight: Theme.weightSemibold
                                        }
                                    }
                                    HoverHandler { id: pillHover; cursorShape: Qt.PointingHandCursor }
                                    TapHandler {
                                        enabled: !root.vm.externalLinkBusy
                                        onTapped: linkPill.modelData.key === "change"
                                                  ? root.vm.chooseExternalVideo()
                                                  : root.vm.removeExternalVideo()
                                    }
                                }
                            }
                        }
                    }

                    VideoPaneControls {
                        id: externalControls
                        Layout.fillWidth: true
                        enabled: root.vm.externalReady && root.vm.canPlayExternal
                        accent: Theme.success
                        playing: root.vm.externalPlaying
                        position: root.vm.externalPosition
                        frame: root.vm.externalFrame
                        totalFrames: root.vm.externalTotalFrames
                        playTooltip: qsTr("Play the external video only")
                        onPlayToggled: root.vm.toggleExternalPlay()
                        onStepRequested: (delta) => root.vm.stepExternalFrames(delta)
                        onSeekRequested: (pos) => root.vm.seekExternalPosition(pos)
                    }
                }
            }

            // Both videos together: available once an alignment result exists.
            Text {
                Layout.fillWidth: true
                visible: root.vm.externalReady && !root.vm.syncPlaybackReady
                text: qsTr("Synchronized playback below turns on after time alignment. Until then, line the videos up with the controls under each one.")
                wrapMode: Text.WordWrap
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            }

            Transport {
                id: transport
                Layout.fillWidth: true
                playing: root.vm.syncPlaying
                enabled: root.vm.canPlay && root.vm.syncPlaybackReady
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

            SyncTrustBar {
                Layout.fillWidth: true
                visible: root.vm.trustVisible
                segments: root.vm.trustSegments
                summary: root.vm.trustSummary
                canReview: root.vm.canReviewTrust
                duration: root.vm.durationSeconds
                position: root.vm.currentTimeSeconds
                onSeekRequested: (seconds) => root.vm.seekAligned(seconds)
                onNextRequested: root.vm.seekNextTrustReview()
            }
        }

        // Top: the alignment result. Bottom (inspectorControls): the two workflow steps
        // with their settings, kept on the bottom edge.
        inspector: Column {
            width: parent ? parent.width : 288
            spacing: Theme.sp2

            Text {
                text: qsTr("Alignment result")
                color: Theme.textPrimary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsSection
                font.weight: Font.DemiBold
            }

            // Before the first run the top stays useful: say what will appear here.
            Rectangle {
                visible: !root.vm.hasAlignmentResult
                width: parent.width
                height: alignmentEmpty.implicitHeight + 2 * Theme.sp3
                radius: Theme.rMd
                color: Theme.bgSurface
                border.width: 1
                border.color: Theme.borderDefault

                Text {
                    id: alignmentEmpty
                    x: Theme.sp3
                    y: Theme.sp3
                    width: parent.width - 2 * Theme.sp3
                    wrapMode: Text.WordWrap
                    lineHeight: Theme.lhNormal
                    text: qsTr("Not aligned yet. Choose a range in step 1 below and run the alignment; the time offset and its confidence appear here.")
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsHelper
                }
            }

            Rectangle {
                visible: root.vm.hasAlignmentResult
                width: parent.width
                height: alignmentSummary.implicitHeight + 2 * Theme.sp2
                radius: Theme.rMd
                color: Theme.bgSubtle

                Column {
                    id: alignmentSummary
                    x: Theme.sp3
                    y: Theme.sp2
                    width: parent.width - 2 * Theme.sp3
                    spacing: 4

                    RowLayout {
                        width: parent.width
                        Badge {
                            text: root.vm.alignmentStateText
                            tone: root.vm.alignmentStateTone
                        }
                        Item { Layout.fillWidth: true }
                        Text {
                            text: qsTr("Confidence")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                        Text {
                            text: root.vm.alignmentConfidenceText
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: Font.DemiBold
                            font.features: { "tnum": 1 }
                        }
                    }
                    Text {
                        width: parent.width
                        text: root.vm.alignmentResultText
                        elide: Text.ElideRight
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }
            }
        }

        inspectorControls: Item {
            width: parent ? parent.width : 288
            height: Math.max(0, steps.implicitHeight - Theme.sp4)

            // The steps run edge to edge, so cancel the inspector's side padding.
            Column {
                id: steps
                x: -Theme.sp4
                y: -Theme.sp4
                width: parent.width + 2 * Theme.sp4
                spacing: 0

                SyncStepSection {
                    id: alignStep
                    width: parent.width
                    number: 1
                    title: qsTr("Time alignment")
                    summary: root.vm.alignmentStepSummary
                    done: root.vm.alignmentConfirmed
                    expanded: root.vm.expandedStep === 1
                    onToggled: root.vm.toggleStep(1)

                    Column {
                        id: rangeBlock
                        width: parent.width
                        spacing: 4
                        Text { text: qsTr("Alignment range"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        Segmented {
                            width: parent.width
                            size: "sm"
                            model: [qsTr("30 s"), qsTr("60 s"), qsTr("120 s"), qsTr("Full")]
                            currentIndex: root.vm.matchRangeIndex
                            onActivated: (idx) => root.vm.setMatchRangeIndex(idx)
                        }
                        Text {
                            width: parent.width
                            wrapMode: Text.WordWrap
                            text: root.vm.matchRangeIndex === 3
                                  ? qsTr("Matches across the whole video. More reliable for long recordings.")
                                  : qsTr("Matches only the start. The rest is estimated from it.")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }

                    RowLayout {
                        visible: root.vm.matchRangeIndex === 3
                        width: parent.width
                        spacing: Theme.sp2
                        Column {
                            Layout.fillWidth: true
                            spacing: 1
                            Text { text: qsTr("Drift compensation"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold }
                            Text { width: parent.width; wrapMode: Text.WordWrap; text: qsTr("Corrects slow clock differences between devices"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        }
                        Switch {
                            checked: root.vm.driftCompensation
                            onToggled: (v) => root.vm.setDriftCompensation(v)
                        }
                    }

                    CollapsibleSection {
                        width: parent.width
                        title: qsTr("Advanced alignment")
                        expanded: false

                        Grid {
                            width: parent.width
                            columns: 2
                            columnSpacing: Theme.sp2
                            rowSpacing: Theme.sp2
                            readonly property real cell: (width - columnSpacing) / 2

                            Column {
                                width: parent.cell
                                spacing: 4
                                Text { text: qsTr("Check interval"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                                Select { width: parent.width; size: "sm"; model: [qsTr("2 min"), qsTr("5 min"), qsTr("10 min")]; currentIndex: root.vm.checkpointIntervalIndex; onActivated: (idx) => root.vm.setCheckpointIntervalIndex(idx) }
                            }
                            Column {
                                width: parent.cell
                                spacing: 4
                                Text { text: qsTr("Check window"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                                Select { width: parent.width; size: "sm"; model: [qsTr("15 s"), qsTr("10 s"), qsTr("25 s")]; currentIndex: root.vm.checkpointWindowIndex; onActivated: (idx) => root.vm.setCheckpointWindowIndex(idx) }
                            }
                            Column {
                                width: parent.cell
                                spacing: 4
                                Text { text: qsTr("Motion sensitivity"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                                Select { width: parent.width; size: "sm"; model: [qsTr("Standard 2.0σ"), qsTr("Sensitive 1.5σ"), qsTr("Relaxed 2.5σ")]; currentIndex: root.vm.motionSigmaIndex; onActivated: (idx) => root.vm.setMotionSigmaIndex(idx) }
                            }
                            Column {
                                width: parent.cell
                                spacing: 4
                                Text { text: qsTr("Max offset"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                                Select { width: parent.width; size: "sm"; model: [qsTr("30 s"), qsTr("60 s"), qsTr("120 s")]; currentIndex: root.vm.maxOffsetIndex; onActivated: (idx) => root.vm.setMaxOffsetIndex(idx) }
                            }
                        }
                    }

                    CollapsibleSection {
                        width: parent.width
                        title: qsTr("Manual start frames")
                        hint: root.vm.manualFramesPending ? qsTr("Not confirmed") : ""
                        expanded: false

                        Text {
                            width: parent.width
                            wrapMode: Text.WordWrap
                            text: qsTr("Find the same moment in both videos with the controls under each video, take those frames, then confirm them.")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }

                        RowLayout {
                            width: parent.width
                            spacing: Theme.sp2
                            Column {
                                Layout.fillWidth: true
                                Layout.preferredWidth: 1
                                spacing: 4
                                Text { text: qsTr("Scene start frame"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                                Input {
                                    id: sceneStartInput
                                    width: parent.width
                                    text: String(root.vm.sceneStartFrame)
                                    onAccepted: root.vm.setSceneStartFrame(text)
                                    onFocusedChanged: if (!focused) root.vm.setSceneStartFrame(text)
                                    // Typing replaces the text binding; keep backend values visible.
                                    Connections {
                                        target: root.vm
                                        function onAlignmentChanged() {
                                            if (!sceneStartInput.focused)
                                                sceneStartInput.text = String(root.vm.sceneStartFrame)
                                        }
                                    }
                                }
                            }
                            Column {
                                Layout.fillWidth: true
                                Layout.preferredWidth: 1
                                spacing: 4
                                Text { text: qsTr("External start frame"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                                Input {
                                    id: externalStartInput
                                    width: parent.width
                                    text: String(root.vm.externalStartFrame)
                                    onAccepted: root.vm.setExternalStartFrame(text)
                                    onFocusedChanged: if (!focused) root.vm.setExternalStartFrame(text)
                                    // Typing replaces the text binding; keep backend values visible.
                                    Connections {
                                        target: root.vm
                                        function onAlignmentChanged() {
                                            if (!externalStartInput.focused)
                                                externalStartInput.text = String(root.vm.externalStartFrame)
                                        }
                                    }
                                }
                            }
                        }
                        Button {
                            width: parent.width
                            text: qsTr("Take frames shown now (%1 · %2)").arg(root.vm.currentFrame).arg(root.vm.externalFrame)
                            icon: "target"
                            variant: "secondary"
                            size: "sm"
                            enabled: root.vm.externalReady
                            onClicked: root.vm.useCurrentFramesAsStart()
                        }
                        Text {
                            visible: text.length > 0
                            width: parent.width
                            wrapMode: Text.WordWrap
                            text: root.vm.manualFramesPreview
                            color: Theme.textSecondary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                        // The explicit confirm for hand-set frames; the footer's
                        // "Confirm manual frames & next" does the same and opens step 2.
                        Button {
                            visible: root.vm.manualFramesPending
                            width: parent.width
                            text: qsTr("Confirm these frames")
                            icon: "check"
                            variant: "success"
                            size: "sm"
                            enabled: root.vm.canConfirmAlignment
                            loading: root.vm.alignmentSaving
                            onClicked: root.vm.confirmManualFrames()
                        }
                    }
                }

                // A strong break between the two workflow steps.
                Rectangle {
                    width: parent.width
                    height: 8
                    color: Theme.bgSubtle
                    Rectangle { width: parent.width; height: 1; color: Theme.borderStrong }
                    Rectangle { y: parent.height - 1; width: parent.width; height: 1; color: Theme.borderStrong }
                }

                SyncStepSection {
                    id: mappingStep
                    width: parent.width
                    number: 2
                    title: qsTr("Gaze mapping")
                    summary: root.vm.mappingStepSummary
                    done: root.vm.gazeTransferCompleted
                    locked: !root.vm.mappingStepUnlocked
                    expanded: root.vm.expandedStep === 2
                    onToggled: root.vm.toggleStep(2)
                    onLockedTapped: root.vm.explainLockedStep(2)

                    Column {
                        id: eventInput
                        width: parent.width
                        spacing: 4
                        Text { text: qsTr("Input events"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        Select {
                            width: parent.width
                            size: "sm"
                            model: root.vm.eventSourceOptions
                            currentIndex: root.vm.selectedEventSourceIndex
                            placeholderText: qsTr("Event source")
                            onActivated: (idx) => root.vm.selectEventSource(idx)
                        }
                    }

                    Column {
                        width: parent.width
                        spacing: 4
                        Text { text: qsTr("Mapping method"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }

                        OptionCard {
                            width: parent.width
                            title: qsTr("Full-sample mapping")
                            badge: qsTr("Recommended")
                            selected: root.vm.mappingModeIndex === 0
                            onClicked: root.vm.setMappingModeIndex(0)

                            Repeater {
                                model: [
                                    qsTr("Fixations: computed from video matching"),
                                    qsTr("Saccades: transferred by formula"),
                                    qsTr("Every sample is kept")
                                ]
                                delegate: Text {
                                    required property string modelData
                                    width: parent ? parent.width : 0
                                    wrapMode: Text.WordWrap
                                    text: modelData
                                    color: Theme.textSecondary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsCaption
                                }
                            }
                        }

                        RowLayout {
                            visible: root.vm.mappingModeIndex >= 2
                            width: parent.width
                            spacing: 6
                            Icon {
                                Layout.alignment: Qt.AlignTop
                                Layout.topMargin: 2
                                name: "alert"
                                size: 13
                                color: Theme.warning
                            }
                            Text {
                                Layout.fillWidth: true
                                wrapMode: Text.WordWrap
                                text: qsTr("The selected method maps fixations only. Saccades get no coordinates.")
                                color: Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                            }
                        }
                    }

                    CollapsibleSection {
                        width: parent.width
                        title: qsTr("Other methods")
                        hint: root.vm.mappingModeIndex === 0 ? "" : qsTr("In use")
                        expanded: root.vm.mappingModeIndex !== 0

                        Repeater {
                            model: [
                                { index: 1, title: qsTr("Per-fixation keyframes"), hint: qsTr("Full-sample output. Slower.") },
                                { index: 2, title: qsTr("Sample-wise MASt3R"), hint: qsTr("Fixations only. Slower.") },
                                { index: 3, title: qsTr("Sample-wise + CoTracker"), hint: qsTr("Fixations only. Highest time and memory use.") },
                                { index: 4, title: qsTr("Legacy anchor tracking"), hint: qsTr("Fixations only. Kept for older results.") }
                            ]
                            delegate: OptionCard {
                                required property var modelData
                                width: parent ? parent.width : 0
                                title: modelData.title
                                hint: modelData.hint
                                selected: root.vm.mappingModeIndex === modelData.index
                                onClicked: root.vm.setMappingModeIndex(modelData.index)
                            }
                        }
                    }

                    Column {
                        width: parent.width
                        spacing: 4
                        Text { text: qsTr("Output"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        Select {
                            width: parent.width
                            size: "sm"
                            model: [qsTr("Result table"), qsTr("Result table + debug frames"), qsTr("Full QA")]
                            currentIndex: root.vm.outputProfileIndex
                            onActivated: (idx) => root.vm.setOutputProfileIndex(idx)
                        }
                        Text {
                            width: parent.width
                            wrapMode: Text.WordWrap
                            text: [
                                qsTr("Writes mapping results only. Fastest."),
                                qsTr("Also saves frames for inspecting individual fixations."),
                                qsTr("Also renders both overlay videos. Slowest.")
                            ][root.vm.outputProfileIndex] || ""
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }

                    CollapsibleSection {
                        width: parent.width
                        title: qsTr("Advanced mapping")
                        expanded: false

                        RowLayout {
                            width: parent.width
                            Text { Layout.fillWidth: true; text: qsTr("Local RANSAC threshold"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                            Text { text: root.vm.ransacThreshold.toFixed(3); color: Theme.primary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold; font.features: { "tnum": 1 } }
                        }
                        Slider {
                            width: parent.width
                            from: 0.010
                            to: 0.050
                            stepSize: 0.001
                            value: root.vm.ransacThreshold
                            onMoved: (v) => root.vm.setRansacThreshold(v)
                        }

                        Text { text: qsTr("MASt3R input size"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        Select {
                            width: parent.width
                            size: "sm"
                            model: [qsTr("256 px (fastest, less accurate)"), qsTr("384 px (recommended)"), qsTr("512 px")]
                            currentIndex: root.vm.mast3rInputSizeIndex
                            onActivated: (idx) => root.vm.setMast3rInputSizeIndex(idx)
                        }

                        Text { text: qsTr("MASt3R precision"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        Select {
                            width: parent.width
                            size: "sm"
                            model: [qsTr("FP16 (recommended)"), qsTr("FP32")]
                            currentIndex: root.vm.mast3rPrecisionIndex
                            onActivated: (idx) => root.vm.setMast3rPrecisionIndex(idx)
                        }
                        Text {
                            width: parent.width
                            wrapMode: Text.WordWrap
                            text: qsTr("FP16 needs an NVIDIA GPU; without one, FP32 is used.")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }
                }
            }
        }

        inspectorFooter: Item {
            id: inspectorFooter
            y: Theme.sp2
            width: wb.inspectorWidth - 1
            height: footerCol.implicitHeight
            Column {
                id: footerCol
                x: Theme.sp4
                width: parent.width - 2 * Theme.sp4
                spacing: Theme.sp2

                RowLayout {
                    width: parent.width
                    spacing: 6
                    Icon {
                        visible: root.vm.error !== ""
                        Layout.alignment: Qt.AlignTop
                        Layout.topMargin: 2
                        name: "alert"
                        size: 13
                        color: Theme.danger
                    }
                    Text {
                        Layout.fillWidth: true
                        // Always two lines tall: stage messages of different length
                        // otherwise change the footer height while a run updates, and the
                        // run button with its progress bar jumps up and down.
                        Layout.preferredHeight: Math.ceil(statusMetrics.lineSpacing * 2)
                        verticalAlignment: Text.AlignTop
                        text: root.vm.error !== "" ? root.vm.error : root.vm.statusText
                        wrapMode: Text.WordWrap
                        maximumLineCount: 2
                        elide: Text.ElideRight
                        FontMetrics {
                            id: statusMetrics
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                        color: root.vm.error !== "" ? Theme.textPrimary : Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }
                Text {
                    width: parent.width
                    text: root.vm.activeStep === 1 ? root.vm.runScopeText : root.vm.mappingScopeText
                    elide: Text.ElideMiddle
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
                RowLayout {
                    visible: root.vm.activeStep === 2 && root.vm.mappingSkipText !== ""
                    width: parent.width
                    spacing: 6
                    Icon {
                        Layout.alignment: Qt.AlignTop
                        Layout.topMargin: 2
                        name: "alert"
                        size: 13
                        color: Theme.warning
                    }
                    Text {
                        Layout.fillWidth: true
                        text: root.vm.mappingSkipText
                        elide: Text.ElideMiddle
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }

                RowLayout {
                    visible: root.vm.activeStep === 1
                    width: parent.width
                    spacing: Theme.sp2
                    RunButton {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        size: "md"
                        text: root.vm.alignmentButtonText
                        runningText: root.vm.alignmentButtonText
                        variant: root.vm.alignmentRunning || root.vm.alignmentNextVisible ? "secondary" : "primary"
                        enabled: root.vm.canRunAlignment
                        blocked: root.vm.alignmentBlocked
                        runState: root.vm.alignmentRunning ? "running" : "idle"
                        progress: root.vm.taskProgress
                        indeterminate: root.vm.taskIndeterminate
                        onClicked: root.vm.runAlignment()
                        onCancelRequested: root.vm.runAlignment()
                    }
                    Button {
                        visible: root.vm.alignmentNextVisible
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        text: root.vm.alignmentNextText
                        variant: "primary"
                        enabled: root.vm.alignmentNextEnabled
                        onClicked: root.vm.alignmentNext()
                    }
                }

                RowLayout {
                    visible: root.vm.activeStep === 2
                    width: parent.width
                    spacing: Theme.sp2
                    RunButton {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        size: "md"
                        text: root.vm.mappingButtonText
                        runningText: root.vm.mappingButtonText
                        variant: root.vm.mappingRunning || root.vm.showCreateSource ? "secondary" : "primary"
                        enabled: root.vm.canRunMapping
                        blocked: root.vm.mappingBlocked
                        runState: root.vm.mappingRunning ? "running" : "idle"
                        progress: root.vm.taskProgress
                        onClicked: root.vm.runMapping()
                        onCancelRequested: root.vm.runMapping()
                    }
                    RunButton {
                        objectName: "createSourceButton"
                        visible: root.vm.showCreateSource && !root.vm.mappingRunning
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        size: "md"
                        text: root.vm.createSourceText
                        // Building cannot be cancelled, so a click does nothing while it runs.
                        runningText: root.vm.createSourceText
                        enabled: root.vm.canCreateSource || root.vm.datasetSaving
                        runState: root.vm.datasetSaving ? "running" : "idle"
                        progress: root.vm.taskProgress
                        onClicked: root.vm.createFullExternalSource()
                    }
                }
            }
        }
    }

    // Onboarding tour anchors (app/viewmodels/guide/sync.py).
    GuideTarget { key: "sync.records"; target: recordList }
    GuideTarget { key: "sync.videos"; target: videoRow }
    GuideTarget { key: "sync.transport"; target: transport }
    GuideTarget { key: "sync.step1"; target: alignStep }
    GuideTarget { key: "sync.range"; target: rangeBlock }
    GuideTarget { key: "sync.footer"; target: inspectorFooter }
    GuideTarget { key: "sync.offset"; target: offsetReadout }
    GuideTarget { key: "sync.step2"; target: mappingStep }

    // Workflow guard: e.g. the mapping step is locked until time alignment is done.
    GuardHint {
        vm: root.vm
        target: ({ "mapping_locked": alignStep, "no_events": eventInput, "pick_events": eventInput, "no_external_video": externalPane })[root.vm.guardKey] || null
        recordList: root.vm.guardKey === "select_records" ? recordList : null
        placement: root.vm.guardKey === "select_records" || root.vm.guardKey === "no_external_video" ? "auto" : "left"
    }


    PerformanceWarningOverlay {
        shown: root.vm.slowWarningOpen
        title: root.vm.slowWarningTitle
        message: root.vm.slowWarningMessage
        severe: root.vm.adaptiveTier === "low"
        onCancelled: root.vm.dismissSlowWarning()
        onContinued: root.vm.confirmSlowMapping()
    }
}

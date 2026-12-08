import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components
import "templates"

// Epoch › Frame Epoch page (Q4, T1 WorkbenchPage).
Item {
    id: root

    required property var vm
    property int activeTab: 0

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

    // Keyboard shortcuts (matching EpochLabelingPage)
    Shortcut { sequence: "Space"; enabled: root.vm.pageVisible; onActivated: root.vm.togglePlayPause() }
    Shortcut { sequence: "Left"; enabled: root.vm.pageVisible; onActivated: root.vm.stepFrames(-1) }
    Shortcut { sequence: "Right"; enabled: root.vm.pageVisible; onActivated: root.vm.stepFrames(1) }
    Shortcut { sequence: "Shift+Left"; enabled: root.vm.pageVisible; onActivated: root.vm.stepFrames(-10) }
    Shortcut { sequence: "Shift+Right"; enabled: root.vm.pageVisible; onActivated: root.vm.stepFrames(10) }
    Shortcut { sequence: "I"; enabled: root.vm.pageVisible; onActivated: root.vm.setInFrame() }
    Shortcut { sequence: "O"; enabled: root.vm.pageVisible; onActivated: root.vm.setOutFrame() }
    Shortcut { sequence: "Ctrl+S"; enabled: root.vm.pageVisible; onActivated: root.vm.saveEpoch() }

    // In-page guard action "Add factor" (EpochLabelsViewModel._guard_action).
    Connections {
        target: root.vm
        function onGuardLocalAction(name) {
            if (name === "add-factor")
                factorSelect.openForAdding()
        }
    }

    WorkbenchPage {
        id: wb
        anchors.fill: parent
        title: qsTr("Frame Epoch")
        subtitle: qsTr("Mark time intervals with experiment conditions")
        showRecords: root.activeTab === 0


        headerActions: RowLayout {
            // One row, every item centred on the same line.
            anchors.verticalCenter: parent ? parent.verticalCenter : undefined
            spacing: Theme.sp2

            HeaderStats {
                Layout.leftMargin: Theme.sp2
                Layout.rightMargin: Theme.sp2
                items: [
                    { label: qsTr("FACTORS"), value: root.vm.designFactorCount },
                    { label: qsTr("LEVELS"), value: root.vm.designLevelCount },
                    { label: qsTr("SAVED"), value: root.vm.savedSections.length, tone: "primary" }
                ]
            }
            Button {
                id: finalizeButton
                text: root.vm.isFinalized ? qsTr("Reopen") : qsTr("Mark recording complete")
                variant: "secondary"
                size: "sm"
                enabled: root.vm.isFinalized || root.vm.canFinalize
                blocked: root.vm.finalizeBlocked
                onClicked: root.vm.isFinalized ? root.vm.reopenSections() : root.vm.finalizeSections()
            }
            Button {
                visible: root.vm.isFinalized
                text: qsTr("Export")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.exportSections()
            }
            Button {
                text: qsTr("Manage versions…")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.manageVersions()
            }
        }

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

        stage: Item {
            anchors.fill: parent

            // Tab 0: Labels stage
            ColumnLayout {
                anchors.fill: parent
                visible: root.activeTab === 0
                spacing: Theme.sp3

                // Stage toolbar (wraps on narrow 1280x800 stages)
                Flow {
                    Layout.fillWidth: true
                    spacing: Theme.sp2

                    Select {
                        width: 250
                        model: root.vm.eventRunOptions
                        currentIndex: root.indexOfOption(root.vm.eventRunOptions, root.vm.selectedEventRunId)
                        placeholderText: qsTr("Video and event source")
                        onActivated: (idx) => {
                            const opts = root.vm.eventRunOptions
                            if (idx >= 0 && idx < opts.length)
                                root.vm.selectEventRun(opts[idx].value)
                        }
                    }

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
                    Chip {
                        text: qsTr("Events")
                        icon: "pulse"
                        checked: root.vm.showEvents
                        onToggled: root.vm.toggleEvents()
                    }
                    Chip {
                        text: qsTr("Epochs")
                        icon: "flag"
                        checked: root.vm.showEpochs
                        onToggled: root.vm.toggleEpochs()
                    }
                    Chip {
                        text: qsTr("Mask")
                        checked: root.vm.showMask
                        onToggled: root.vm.toggleMask()
                    }
                    Chip {
                        text: qsTr("Semantic")
                        checked: root.vm.showSemantic
                        onToggled: root.vm.toggleSemantic()
                    }
                }

                // Video + Transport
                VideoStage {
                    id: stageVideo
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumHeight: 240
                    overlayLabel: root.vm.overlayLabel
                    overlayMeta: root.vm.overlayMeta
                    loading: root.vm.videoLoading
                    loadingText: qsTr("Loading video…")
                    frameSize: videoFrame.hasFrame ? videoFrame.frameSize : Qt.size(16, 9)

                    content: VideoFrameItem {
                        id: videoFrame
                        anchors.fill: parent
                        Component.onCompleted: root.vm.attach_video_item(videoFrame)
                    }
                }

                Transport {
                    id: transportBar
                    Layout.fillWidth: true
                    playing: root.vm.playing
                    enabled: root.vm.canPlay
                    speedIndex: root.vm.speedIndex
                    position: root.vm.durationSeconds > 0 ? Math.max(0, Math.min(1, root.vm.currentTimeSeconds / root.vm.durationSeconds)) : 0
                    currentTimeText: root.formatSeconds(root.vm.currentTimeSeconds)
                    endTimeText: root.formatSeconds(root.vm.durationSeconds)
                    frameText: qsTr("Frame %1").arg(root.vm.currentFrame)
                    showInOut: true
                    onPlayToggled: root.vm.togglePlayPause()
                    onStepRequested: (delta) => root.vm.stepFrames(delta)
                    onSeekRequested: (pos) => root.vm.seekSeconds(pos * root.vm.durationSeconds)
                    onMarkInRequested: root.vm.setInFrame()
                    onMarkOutRequested: root.vm.setOutFrame()
                    onSpeedChanged: (idx) => {
                        const rates = [0.5, 1.0, 2.0]
                        if (idx >= 0 && idx < rates.length)
                            root.vm.setPlaybackRate(rates[idx])
                    }
                }

                Timeline {
                    Layout.fillWidth: true
                    laneSet: root.vm.timelineLaneSet
                    duration: root.vm.durationSeconds
                    position: root.vm.currentTimeSeconds
                    defaultSpan: 30
                    onSeekRequested: (seconds) => root.vm.seekSeconds(seconds)
                }
            }
        }

        // Top: the saved epochs, filling the room. Bottom (inspectorControls): the
        // interval being labelled, its frames, factor and level.
        inspector: [
            Column {
                id: savedEpochs
                width: parent ? parent.width : 288
                spacing: Theme.sp2

                RowLayout {
                    id: savedEpochsHeader
                    width: parent.width
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("Saved epochs")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                    Badge {
                        text: String(root.vm.savedSections.length)
                        tone: "neutral"
                    }
                }

                Flickable {
                    objectName: "savedEpochList"
                    // The list fills the room above the label settings.
                    readonly property real freeHeight: wb.inspectorTopRoom - savedEpochsHeader.height - savedEpochs.spacing
                    width: parent.width
                    height: Math.max(Math.min(savedListCol.implicitHeight, 120), freeHeight)
                    contentWidth: width
                    contentHeight: savedListCol.implicitHeight
                    clip: true
                    boundsBehavior: Flickable.StopAtBounds

                    KeyedColumn {
                        id: savedListCol
                        width: parent.width
                        rows: root.vm.savedSections
                        // Another recording: the new list applies at once.
                        resetToken: root.vm.selectedRecordingIndex
                        delegate: Rectangle {
                            id: secRow
                            required property var modelData
                            width: savedListCol.width
                            height: 36
                            radius: Theme.rMd
                            color: secRow.modelData.editing ? Theme.primarySubtle : (secHover.hovered ? Theme.bgHover : "transparent")
                            border.width: secRow.modelData.editing ? 1 : 0
                            border.color: Theme.primaryBorder

                            HoverHandler { id: secHover }

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: Theme.sp2
                                anchors.rightMargin: Theme.sp1
                                spacing: Theme.sp2

                                Rectangle {
                                    width: 8
                                    height: 8
                                    radius: height / 2
                                    color: secRow.modelData.color
                                }

                                Text {
                                    Layout.fillWidth: true
                                    text: secRow.modelData.label
                                    elide: Text.ElideRight
                                    color: Theme.textPrimary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsLabel
                                    font.weight: Font.Medium
                                    MouseArea {
                                        anchors.fill: parent
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: root.vm.editSection(secRow.modelData.id)
                                    }
                                }

                                // GPS-computed intervals sit beside frame-labelled ones.
                                Badge {
                                    visible: secRow.modelData.gps === true
                                    text: "GPS"
                                    tone: "neutral"
                                }

                                Text {
                                    text: secRow.modelData.range
                                    color: Theme.textMuted
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsCaption
                                    font.features: { "tnum": 1 }
                                }

                                IconButton {
                                    visible: !root.vm.isFinalized
                                    icon: "x"
                                    tooltip: qsTr("Delete interval")
                                    onClicked: root.vm.deleteSection(secRow.modelData.id)
                                }
                            }
                        }
                    }
                }
            }
        ]

        // Dense settings tray: small controls, factor and level side by side.
        inspectorControls: [
            Column {
                width: parent ? parent.width : 288
                spacing: wb.controlSpacing

                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Text {
                        Layout.fillWidth: true
                        text: root.vm.isEditingSection ? qsTr("Edit interval") : qsTr("Label interval")
                        elide: Text.ElideRight
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        font.weight: Font.DemiBold
                    }
                    Button {
                        visible: root.vm.isEditingSection
                        text: qsTr("Cancel")
                        variant: "ghost"
                        size: "sm"
                        onClicked: root.vm.cancelEdit()
                    }
                    Button {
                        id: markerButton
                        text: qsTr("Generate from markers…")
                        variant: "secondary"
                        size: "sm"
                        enabled: root.vm.canPlay && !root.vm.isFinalized
                        onClicked: root.vm.openMarkerDialog()
                    }
                }

                RowLayout {
                    id: frameRange
                    width: parent.width
                    spacing: Theme.sp2
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: wb.controlLabelGap
                        Text {
                            text: qsTr("START FRAME")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: 11
                            font.weight: Font.DemiBold
                        }
                        FrameField {
                            width: parent.width
                            size: "sm"
                            from: 0
                            to: Math.max(0, root.vm.totalFrames - 1)
                            currentFrame: root.vm.totalFrames > 0 ? root.vm.currentFrame : -1
                            value: root.vm.startFrame
                            onValueModified: (v) => root.vm.setStartFrame(Math.round(v))
                        }
                    }
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: wb.controlLabelGap
                        Text {
                            text: qsTr("END FRAME")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: 11
                            font.weight: Font.DemiBold
                        }
                        FrameField {
                            width: parent.width
                            size: "sm"
                            from: 0
                            to: Math.max(0, root.vm.totalFrames - 1)
                            currentFrame: root.vm.totalFrames > 0 ? root.vm.currentFrame : -1
                            value: root.vm.endFrame
                            onValueModified: (v) => root.vm.setEndFrame(Math.round(v))
                        }
                    }
                }

                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2

                    Column {
                        id: factorField
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: wb.controlLabelGap
                        Text {
                            text: qsTr("Factor")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: 11
                            font.weight: Font.DemiBold
                        }
                        Select {
                            id: factorSelect
                            width: parent.width
                            size: "sm"
                            menuMinWidth: 230
                            model: root.vm.factorOptions
                            currentIndex: root.indexOfOption(root.vm.factorOptions, root.vm.selectedFactorId)
                            placeholderText: qsTr("Select factor")
                            manageable: true
                            busy: root.vm.designBusy
                            addLabel: qsTr("Add factor")
                            addPlaceholder: qsTr("Factor name, e.g. Road type")
                            removeTooltip: qsTr("Remove factor")
                            onActivated: (idx) => {
                                const opts = root.vm.factorOptions
                                if (idx >= 0 && idx < opts.length)
                                    root.vm.selectFactor(opts[idx].value)
                            }
                            onAddRequested: (name) => root.vm.addFactor(name, "draft")
                            onRemoveRequested: (idx) => {
                                designRemovalDialog.setOrigin(factorSelect)
                                root.vm.removeFactor(root.vm.factorOptions[idx].value)
                            }
                        }
                    }

                    Column {
                        id: levelField
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: wb.controlLabelGap
                        Text {
                            text: qsTr("Level")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: 11
                            font.weight: Font.DemiBold
                        }
                        Select {
                            id: levelSelect
                            width: parent.width
                            size: "sm"
                            menuAlign: "right"
                            menuMinWidth: 230
                            enabled: root.vm.selectedFactorId !== ""
                            model: root.vm.levelOptions
                            currentIndex: root.indexOfOption(root.vm.levelOptions, root.vm.selectedLevelId)
                            placeholderText: qsTr("Select level")
                            manageable: true
                            busy: root.vm.designBusy
                            addLabel: qsTr("Add level")
                            addPlaceholder: qsTr("Level name, e.g. Highway")
                            removeTooltip: qsTr("Remove level")
                            onActivated: (idx) => {
                                const opts = root.vm.levelOptions
                                if (idx >= 0 && idx < opts.length)
                                    root.vm.selectLevel(opts[idx].value)
                            }
                            onAddRequested: (name) => root.vm.addLevel(root.vm.selectedFactorId, name, "draft")
                            onRemoveRequested: (idx) => {
                                designRemovalDialog.setOrigin(levelSelect)
                                root.vm.removeLevel(root.vm.selectedFactorId, root.vm.levelOptions[idx].value)
                            }
                        }
                    }
                }

                Text {
                    visible: root.vm.saveStateText !== ""
                    width: parent.width
                    text: root.vm.saveStateText
                    wrapMode: Text.WordWrap
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
            }
        ]

        inspectorFooter: Item {
            y: Theme.sp2
            width: wb.inspectorWidth - 1
            height: saveBtn.implicitHeight
            Button {
                id: saveBtn
                x: Theme.sp4
                width: parent.width - 2 * Theme.sp4
                text: root.vm.saveButtonText
                variant: "primary"
                enabled: root.vm.canSave
                blocked: root.vm.saveBlocked
                onClicked: root.vm.saveEpoch()
            }
        }
    }

    // Onboarding tour anchors (viewmodels/guide/epoch_labels.py).
    GuideTarget { key: "epochLabels.records"; target: recordList }
    GuideTarget { key: "epochLabels.design"; target: factorField }
    GuideTarget { key: "epochLabels.video"; target: stageVideo }
    GuideTarget { key: "epochLabels.transport"; target: transportBar }
    GuideTarget { key: "epochLabels.markers"; target: markerButton }
    GuideTarget { key: "epochLabels.frames"; target: frameRange }
    GuideTarget { key: "epochLabels.factor"; target: factorField }
    GuideTarget { key: "epochLabels.save"; target: saveBtn }
    GuideTarget { key: "epochLabels.saved"; target: savedEpochs }
    GuideTarget { key: "epochLabels.finalize"; target: finalizeButton }

    // Workflow guard hints: frames what has to be done first (vm.guardKey).
    GuardHint {
        vm: root.vm
        target: ({
            "finalized": finalizeButton,
            "no_design": factorField,
            "pick_level": factorField,
            "frame_order": frameRange,
            "frame_range": frameRange,
            "no_sections": savedEpochs
        })[root.vm.guardKey] || null
        // Factor and Level are two pickers: the ring covers both.
        focusRect: (root.vm.guardKey === "no_design" || root.vm.guardKey === "pick_level")
            ? Qt.rect(0, 0, levelField.x + levelField.width - factorField.x,
                      Math.max(factorField.height, levelField.y + levelField.height - factorField.y))
            : Qt.rect(0, 0, 0, 0)
        // The header button is at the top edge: the bubble goes under it.
        placement: root.vm.guardKey === "finalized" ? "bottom" : "left"
    }

    // A factor or level that saved work uses: list what its removal releases.
    DesignRemovalDialog {
        id: designRemovalDialog
        prompt: root.vm.removalPrompt
        onConfirmed: root.vm.confirmDesignRemoval()
        onCancelled: root.vm.cancelDesignRemoval()
    }
}

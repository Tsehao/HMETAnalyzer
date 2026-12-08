import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components
import "templates"

// AOI Define page (Q5.3, T1 WorkbenchPage).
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

    Shortcut { sequence: "Space"; enabled: root.vm.pageVisible; onActivated: root.vm.togglePlayPause() }
    Shortcut { sequence: "Left"; enabled: root.vm.pageVisible; onActivated: root.vm.stepFrames(-1) }
    Shortcut { sequence: "Right"; enabled: root.vm.pageVisible; onActivated: root.vm.stepFrames(1) }

    WorkbenchPage {
        id: wb
        anchors.fill: parent
        title: qsTr("AOI Define")
        subtitle: qsTr("Mark areas of interest on scene frames and map fixations onto them")

        headerActions: [
            // AOI count: a quiet framed readout, as tall as the small buttons beside it.
            Rectangle {
                objectName: "aoiCountReadout"
                implicitWidth: aoiCountRow.implicitWidth + 2 * Theme.sp2
                width: implicitWidth
                implicitHeight: runMonitorButton.controlHeight
                height: implicitHeight
                radius: Theme.rMd
                color: Theme.bgSubtle
                border.width: 1
                border.color: Theme.borderDefault

                Row {
                    id: aoiCountRow
                    anchors.centerIn: parent
                    spacing: 6
                    Icon {
                        anchors.verticalCenter: parent.verticalCenter
                        name: "layers"
                        size: 14
                        color: Theme.textSecondary
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: qsTr("AOIS")
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsControlSm
                        font.weight: Theme.weightMedium
                        font.capitalization: Theme.groupCapitalization
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: String(root.vm.aois.length)
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsControlSm
                        font.weight: Theme.weightSemibold
                        font.features: { "tnum": 1 }
                    }
                }
            },
            Button {
                id: runMonitorButton
                text: qsTr("Run Monitor")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.openRunMonitor()
            },
            Button {
                text: qsTr("Review")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.openReview()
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

            Flow {
                Layout.fillWidth: true
                spacing: Theme.sp2

                Select {
                    id: videoSourceSelect
                    width: 260
                    model: root.vm.analysisSourceOptions
                    currentIndex: root.indexOfOption(root.vm.analysisSourceOptions, root.vm.selectedAnalysisSourceId)
                    placeholderText: qsTr("Video source")
                    onActivated: (idx) => {
                        const opts = root.vm.analysisSourceOptions
                        if (idx >= 0 && idx < opts.length)
                            root.vm.selectAnalysisSource(opts[idx].value)
                    }
                }

                // Same size as the picker. A disabled Select takes no clicks, so the wrapper
                // listens while the picker is locked and explains why.
                Item {
                    objectName: "aoiEventPreviewPicker"
                    width: eventRunSelect.width
                    height: eventRunSelect.height

                    Select {
                        id: eventRunSelect
                        width: 200
                        model: root.vm.eventRunOptions
                        currentIndex: root.indexOfOption(root.vm.eventRunOptions, root.vm.selectedEventRunId)
                        placeholderText: qsTr("Preview: Event run")
                        // External sources use the event projection saved with Sync.
                        enabled: !root.vm.selectedAnalysisSourceId.startsWith("sync:")
                        onActivated: (idx) => {
                            const opts = root.vm.eventRunOptions
                            if (idx >= 0 && idx < opts.length)
                                root.vm.selectEventRun(opts[idx].value)
                        }
                    }

                    TapHandler {
                        enabled: !eventRunSelect.enabled
                        onTapped: root.vm.explainEventPreviewLocked()
                    }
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
                Chip {
                    text: qsTr("AOI masks")
                    checked: root.vm.showMasks
                    onToggled: root.vm.toggleMasks()
                }
            }

            VideoStage {
                id: videoStage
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
                    promptCursor: root.vm.samEditing && !root.vm.samSegmenting
                    Component.onCompleted: root.vm.attach_video_item(videoFrame)
                    onClicked: (vx, vy) => root.vm.clickVideo(vx, vy)
                }
            }

            Transport {
                Layout.fillWidth: true
                playing: root.vm.playing
                enabled: root.vm.canPlay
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
                laneSet: root.vm.timelineLaneSet
                duration: root.vm.durationSeconds
                position: root.vm.currentTimeSeconds
                defaultSpan: 6
                onSeekRequested: (seconds) => root.vm.seekSeconds(seconds)
            }
        }

        // Top: the AOI library and what defining an AOI shows, stacked downwards; the
        // list fills the room. Bottom (inspectorControls): the mapping run settings.
        inspector: [
            // Section 1: AOI library
            Column {
                id: aoiLibrarySection
                width: parent ? parent.width : 288
                spacing: Theme.sp2
                // As wide as the widest kind badge, so every badge centres on one line.
                readonly property int kindColumnWidth: {
                    let w = 28
                    const rows = root.vm.aois
                    for (let i = 0; i < rows.length; ++i)
                        w = Math.max(w, Math.ceil(kindMetrics.advanceWidth(rows[i].tag || "")) + 16)
                    return w
                }

                FontMetrics { id: kindMetrics; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold }

                RowLayout {
                    id: aoiLibraryHeader
                    width: parent.width
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("AOI library")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                    Badge { text: String(root.vm.aois.length); tone: "neutral" }
                }

                RowLayout {
                    id: aoiSourceRow
                    width: parent.width
                    spacing: Theme.sp2
                    Button {
                        objectName: "aoiFrameButton"
                        Layout.fillWidth: true
                        text: qsTr("Frame")
                        variant: root.vm.frameAoiDeemphasized ? "muted" : "secondary"
                        size: "sm"
                        onClicked: root.vm.newFrameAoi()
                    }
                    Button {
                        id: aoiPhotoButton
                        objectName: "aoiPhotoButton"
                        Layout.fillWidth: true
                        text: qsTr("Photo")
                        variant: enabled ? "secondary" : "muted"
                        size: "sm"
                        enabled: root.vm.photoAoiAvailable
                        onClicked: {
                            // The Photo AOI dialog opens from the view model; it grows from here.
                            photoModelDialog.setOrigin(aoiPhotoButton)
                            root.vm.newPhotoAoi()
                        }
                    }
                    Button {
                        objectName: "aoiYoloButton"
                        Layout.fillWidth: true
                        text: qsTr("YOLO")
                        variant: "secondary"
                        size: "sm"
                        onClicked: root.vm.newYoloAoi()
                    }
                }

                Column {
                    id: samEditingColumn
                    width: parent.width
                    spacing: Theme.sp2
                    visible: root.vm.samEditing

                    Text {
                        width: parent.width
                        wrapMode: Text.WordWrap
                        text: root.vm.samSegmenting
                              ? qsTr("SAM2 is segmenting the paused frame…")
                              : qsTr("Click the paused frame to add points, then save the AOI.")
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp2
                        Button { Layout.fillWidth: true; text: qsTr("Undo"); variant: "secondary"; size: "sm"; enabled: !root.vm.samSegmenting; onClicked: root.vm.undoSamPoint() }
                        Button { Layout.fillWidth: true; text: qsTr("Clear"); variant: "secondary"; size: "sm"; enabled: !root.vm.samSegmenting; onClicked: root.vm.clearSamPoints() }
                        Button { Layout.fillWidth: true; text: qsTr("Cancel"); variant: "secondary"; size: "sm"; onClicked: root.vm.cancelFrameAoi() }
                    }
                    Button {
                        width: parent.width
                        text: qsTr("Save AOI")
                        variant: "primary"
                        size: "sm"
                        enabled: root.vm.canSaveFrameAoi
                        blocked: root.vm.saveFrameAoiBlocked
                        onClicked: root.vm.saveFrameAoi()
                    }
                }

                Flickable {
                    id: aoiListFlick
                    objectName: "defineAoiList"
                    // The list fills the room above the mapping run settings.
                    readonly property real freeHeight: wb.inspectorTopRoom
                        - aoiLibraryHeader.height - aoiSourceRow.height - 2 * aoiLibrarySection.spacing
                        - (samEditingColumn.visible ? samEditingColumn.height + aoiLibrarySection.spacing : 0)
                    visible: root.vm.aois.length > 0
                    width: parent.width
                    height: Math.max(Math.min(aoiListCol.implicitHeight, 172), freeHeight)
                    contentWidth: width
                    contentHeight: aoiListCol.implicitHeight
                    clip: true
                    boundsBehavior: Flickable.StopAtBounds

                    KeyedColumn {
                        id: aoiListCol
                        objectName: "aoiLibraryList"
                        width: parent.width
                        rowSpacing: Theme.sp2
                        rows: root.vm.aois
                        // Another recording or source: the new list applies at once.
                        resetToken: root.vm.selectedRecordingIndex + "/" + root.vm.selectedAnalysisSourceId
                        delegate: Rectangle {
                            id: aoiCard
                            required property var modelData
                            width: aoiListCol.width
                            height: 52
                            radius: Theme.rMd
                            color: root.vm.selectedAoiId === modelData.id ? Theme.primarySubtle : Theme.bgSurface
                            border.width: 1
                            border.color: root.vm.selectedAoiId === modelData.id ? Theme.primaryBorder : Theme.borderDefault

                            MouseArea {
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                onClicked: root.vm.selectAoi(aoiCard.modelData.id)
                            }

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: Theme.sp2
                                anchors.rightMargin: Theme.sp1
                                spacing: Theme.sp2

                                Rectangle {
                                    width: 10
                                    height: 10
                                    radius: height / 2
                                    color: aoiCard.modelData.color
                                }

                                Column {
                                    Layout.fillWidth: true
                                    spacing: 1
                                    RowLayout {
                                        width: parent.width
                                        spacing: Theme.sp1
                                        Text {
                                            Layout.fillWidth: true
                                            text: aoiCard.modelData.name
                                            elide: Text.ElideRight
                                            color: Theme.textPrimary
                                            font.family: Theme.fontFamily
                                            font.pixelSize: Theme.fsLabel
                                            font.weight: Font.DemiBold
                                        }
                                    }
                                    Text {
                                        width: parent.width
                                        text: aoiCard.modelData.subtitle
                                        elide: Text.ElideRight
                                        color: Theme.textMuted
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsCaption
                                    }
                                }

                                // Kind (YOLO / Photo / …) across both lines, one width in
                                // every card so the badges line up (as on AOI Review).
                                Item {
                                    Layout.preferredWidth: aoiLibrarySection.kindColumnWidth
                                    Layout.fillHeight: true
                                    Badge {
                                        anchors.centerIn: parent
                                        visible: aoiCard.modelData.tag !== ""
                                        text: aoiCard.modelData.tag
                                        tone: "info"
                                    }
                                }

                                IconButton {
                                    icon: "x"
                                    onClicked: root.vm.deleteAoi(aoiCard.modelData.id)
                                }
                            }
                        }
                    }
                }
            }
        ]

        inspectorControls: [
            // Mapping run settings
            Column {
                id: mappingParamsSection
                width: parent ? parent.width : 288
                spacing: wb.controlSpacing

                RowLayout {
                    width: parent.width
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("Mapping run")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        font.weight: Font.DemiBold
                    }
                    Badge {
                        text: root.vm.pipelineBadgeText
                        tone: root.vm.frameAoiDeemphasized ? "warning" : "neutral"
                    }
                }

                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: wb.controlLabelGap
                        Text { text: qsTr("Frame coverage"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        Select {
                            width: parent.width
                            size: "sm"
                            model: ["25%", "50%", "100%"]
                            currentIndex: root.vm.coverageModeIndex
                            onActivated: (idx) => root.vm.setCoverageModeIndex(idx)
                        }
                    }
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: wb.controlLabelGap
                        Text { text: qsTr("Candidates per frame"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        Stepper {
                            width: parent.width
                            size: "sm"
                            from: 1
                            to: 16
                            value: root.vm.shortlistMax
                            onValueModified: (v) => root.vm.setShortlistMax(Math.round(v))
                        }
                    }
                }

                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: wb.controlLabelGap
                        Text { text: qsTr("Minimum match score"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        Stepper {
                            width: parent.width
                            size: "sm"
                            from: 0.1
                            to: 0.99
                            stepSize: 0.05
                            decimals: 2
                            value: root.vm.matchedScoreMin
                            onValueModified: (v) => root.vm.setMatchedScoreMin(v)
                        }
                    }
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: wb.controlLabelGap
                        Text { text: qsTr("Lead margin"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        Stepper {
                            width: parent.width
                            size: "sm"
                            from: 0.0
                            to: 0.5
                            stepSize: 0.02
                            decimals: 2
                            value: root.vm.matchedMarginMin
                            onValueModified: (v) => root.vm.setMatchedMarginMin(v)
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

                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    visible: statusText.text !== "" || (root.vm.mappingRunning && root.vm.mappingPercentText !== "")

                    Icon {
                        visible: root.vm.error !== ""
                        Layout.alignment: Qt.AlignTop
                        Layout.topMargin: 2
                        name: "alert"
                        size: 13
                        color: Theme.danger
                    }
                    Text {
                        id: statusText
                        Layout.fillWidth: true
                        text: root.vm.error !== "" ? root.vm.error : root.vm.mappingStatusText
                        wrapMode: Text.WordWrap
                        maximumLineCount: 2
                        elide: Text.ElideRight
                        color: root.vm.error !== "" ? Theme.textPrimary : Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                    Text {
                        Layout.alignment: Qt.AlignTop
                        visible: root.vm.mappingRunning && root.vm.mappingPercentText !== ""
                        text: root.vm.mappingPercentText
                        color: Theme.primary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                        font.weight: Font.DemiBold
                        font.features: { "tnum": 1 }
                    }
                }
                ProgressBar {
                    visible: root.vm.mappingRunning
                    width: parent.width
                    height: 8
                    value: root.vm.mappingProgress
                    indeterminate: root.vm.mappingProgress <= 0
                }
                RunButton {
                    id: runMappingButton
                    width: parent.width
                    size: "md"
                    text: root.vm.mappingRunning
                          ? qsTr("Running mapping…")
                          : root.vm.mappingDone
                            ? qsTr("Map again · %1 recording(s)").arg(root.vm.checkedIndexes.length)
                            : (root.vm.checkedIndexes.length > 0
                               ? qsTr("Run mapping · %1 recording(s)").arg(root.vm.checkedIndexes.length)
                               : qsTr("Run mapping"))
                    variant: root.vm.mappingDone ? "secondary" : "primary"
                    runningText: qsTr("Running mapping…")
                    enabled: root.vm.canRunMapping
                    blocked: root.vm.mappingBlocked
                    runState: root.vm.mappingRunning ? "running" : "idle"
                    progress: root.vm.mappingProgress
                    onClicked: root.vm.runMapping()
                    onCancelRequested: root.vm.runMapping()
                }
                // After a completed run: go straight to checking its results.
                Button {
                    objectName: "aoiReviewResultsButton"
                    width: parent.width
                    visible: root.vm.mappingDone
                    text: qsTr("Review mapping results")
                    variant: "primary"
                    size: "md"
                    onClicked: root.vm.openReview()
                }
                Text {
                    width: parent.width
                    text: qsTr("Mapping uses each AOI's own source; the event picker only changes the preview")
                    wrapMode: Text.WordWrap
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
            }
        }
    }

    // Workflow guard hints: frames what has to be done first (vm.guardKey).
    GuardHint {
        vm: root.vm
        target: ({ "no_aoi": aoiLibrarySection, "no_candidate": videoStage, "sync_event_preview": eventRunSelect })[root.vm.guardKey] || null
        recordList: root.vm.guardKey === "select_records" ? recordList : null
    }

    PerformanceWarningOverlay {
        shown: root.vm.slowWarningOpen
        title: root.vm.slowWarningTitle
        message: root.vm.slowWarningMessage
        severe: root.vm.adaptiveTier === "low"
        primaryActionText: root.vm.slowWarningShowYolo ? qsTr("Use YOLO") : ""
        onCancelled: root.vm.dismissSlowWarning()
        onContinued: root.vm.confirmSlowAction()
        onPrimaryActionClicked: root.vm.switchToYoloFromWarning()
    }

    // Photo model check before mapping (training, review, failures). Phases come from the ViewModel.
    PhotoModelDialog {
        id: photoModelDialog
        vm: root.vm
    }

    // Onboarding tour anchors (app/viewmodels/guide/aoi_define.py).
    GuideTarget { key: "aoiDefine.videoSource"; target: videoSourceSelect }
    GuideTarget { key: "aoiDefine.eventPreview"; target: eventRunSelect }
    GuideTarget { key: "aoiDefine.video"; target: videoStage }
    GuideTarget { key: "aoiDefine.libraryTabs"; target: aoiSourceRow }
    GuideTarget { key: "aoiDefine.photoAoi"; target: aoiPhotoButton }
    GuideTarget { key: "aoiDefine.library"; target: aoiLibrarySection }
    GuideTarget { key: "aoiDefine.recordList"; target: recordList }
    GuideTarget { key: "aoiDefine.mappingParams"; target: mappingParamsSection }
    GuideTarget { key: "aoiDefine.run"; target: runMappingButton }
    GuideTarget { key: "aoiDefine.monitorLink"; target: runMonitorButton }
}

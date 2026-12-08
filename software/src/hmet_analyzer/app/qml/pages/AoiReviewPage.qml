import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components
import "templates"

// AOI Review page: aligns with 0.1.4 3-column workbench (Recordings | Stage + 3-lane Review Timeline | AOI Library + Version + Manual Review).
Item {
    id: root

    required property var vm
    // The review can be finished: "Confirm review complete" becomes the screen's one primary.
    readonly property bool reviewReadyToFinish: vm.canPublishReview && !vm.publishReviewBlocked && vm.reviewState !== "complete"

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

    WorkbenchPage {
        id: wb
        anchors.fill: parent
        title: qsTr("AOI Review")
        subtitle: qsTr("Verify mapped fixations and refine AOI labels")

        headerActions: [
            HeaderStats {
                id: headerKpiRow
                anchors.verticalCenter: parent ? parent.verticalCenter : undefined
                items: [
                    { label: qsTr("VERSION"), value: root.vm.mappingVersionText },
                    { label: qsTr("FIXATIONS"), value: root.vm.fixationCount },
                    {
                        label: qsTr("LOW CONF"),
                        value: root.vm.lowConfidenceCount,
                        tone: root.vm.lowConfidenceCount > 0 ? "warning" : ""
                    }
                ]
            },
            Button {
                text: qsTr("AOI Define")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.openDefine()
            },
            Button {
                text: qsTr("Manage versions…")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.manageVersions()
            }
        ]

        // Left rail: Recordings list (consistent with 0.1.4 & AOI Define)
        records: RecordList {
            id: recordList
            anchors.fill: parent
            model: root.vm.recordings
            currentIndex: root.vm.selectedRecordingIndex
            multiSelect: false
            onActivated: (idx) => root.vm.activateRecording(idx)
        }

        // Center stage: Toolbar + Video + Transport + 3-lane Review Timeline
        stage: ColumnLayout {
            anchors.fill: parent
            spacing: Theme.sp3

            Flow {
                id: reviewToolbar
                Layout.fillWidth: true
                spacing: Theme.sp2

                Select {
                    // Narrower on small windows, so the toolbar stays on one row and the video keeps the height.
                    width: Math.max(120, Math.min(260, reviewToolbar.width - gazeChip.width - trailChip.width - masksChip.width
                                                       - prevButton.width - nextButton.width - 5 * reviewToolbar.spacing))
                    model: root.vm.analysisSourceOptions
                    currentIndex: root.indexOfOption(root.vm.analysisSourceOptions, root.vm.selectedAnalysisSourceId)
                    placeholderText: qsTr("Video source")
                    onActivated: (idx) => {
                        const opts = root.vm.analysisSourceOptions
                        if (idx >= 0 && idx < opts.length)
                            root.vm.selectAnalysisSource(opts[idx].value)
                    }
                }

                Chip {
                    id: gazeChip
                    text: qsTr("Gaze")
                    icon: "target"
                    checked: root.vm.showGaze
                    onToggled: root.vm.toggleGaze()
                }
                Chip {
                    id: trailChip
                    text: qsTr("Gaze trail")
                    checked: root.vm.showGazeTrail
                    onToggled: root.vm.toggleGazeTrail()
                }
                Chip {
                    id: masksChip
                    text: qsTr("Mapping masks")
                    checked: root.vm.showMappingMasks
                    onToggled: root.vm.toggleMappingMasks()
                }

                Button {
                    id: prevButton
                    text: qsTr("‹ Prev")
                    variant: "secondary"
                    size: "sm"
                    enabled: root.vm.selectedFixationIndex > 0
                    onClicked: root.vm.prevFixation()
                }
                Button {
                    id: nextButton
                    text: qsTr("Next ›")
                    variant: "secondary"
                    size: "sm"
                    enabled: root.vm.selectedFixationIndex >= 0 && root.vm.selectedFixationIndex + 1 < root.vm.fixationCount
                    onClicked: root.vm.nextFixation()
                }
            }

            VideoStage {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 220
                overlayLabel: root.vm.overlayLabel
                overlayMeta: root.vm.overlayMeta
                loading: root.vm.videoLoading
                loadingText: qsTr("Loading video…")
                frameSize: videoFrame.hasFrame ? videoFrame.frameSize : Qt.size(16, 9)

                content: VideoFrameItem {
                    id: videoFrame
                    anchors.fill: parent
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
                id: reviewTimeline
                Layout.fillWidth: true
                title: qsTr("Timeline")
                laneSet: root.vm.timelineLaneSet
                legend: root.vm.reviewTimelineLegend
                legendTitle: qsTr("Mapping confidence")
                nameWidth: 88
                laneHeight: 22
                duration: root.vm.durationSeconds
                position: root.vm.currentTimeSeconds
                defaultSpan: 10
                onSeekRequested: (seconds) => root.vm.seekSeconds(seconds)
            }
        }

        // Right inspector: the AOI library fills the top; the mapping version and the
        // fixation review controls sit at the bottom (inspectorControls).
        inspector: [
            // Section 1: AOI library (selectable cards, matching AOI Define)
            // The list takes the free height, so the version and review sections sit at the bottom.
            Column {
                id: aoiLibrarySection
                width: parent ? parent.width : 288
                spacing: Theme.sp2
                // Card layout shared by the header, so the title starts where the cards'
                // colour dots do and the count sits over the kind column.
                readonly property int cardPadX: Theme.sp2
                readonly property int nameInset: cardPadX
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
                    spacing: Theme.sp2
                    Text {
                        Layout.fillWidth: true
                        Layout.leftMargin: aoiLibrarySection.nameInset
                        text: qsTr("AOI library")
                        elide: Text.ElideRight
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                    Text {
                        text: qsTr("↑↓ · 1–9")
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: 11
                    }
                    Item {
                        Layout.rightMargin: aoiLibrarySection.cardPadX + 1
                        implicitWidth: aoiLibrarySection.kindColumnWidth
                        implicitHeight: countBadge.height
                        Badge { id: countBadge; anchors.centerIn: parent; text: String(root.vm.aois.length); tone: "neutral" }
                    }
                }

                Text {
                    id: noAoisText
                    visible: root.vm.aois.length === 0
                    width: parent.width
                    text: qsTr("No AOIs defined for this project.")
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }

                Flickable {
                    objectName: "reviewAoiList"
                    // The list fills the room above the bottom controls.
                    readonly property real freeHeight: wb.inspectorTopRoom
                        - aoiLibraryHeader.height - aoiLibrarySection.spacing
                        - (noAoisText.visible ? noAoisText.height + aoiLibrarySection.spacing : 0)
                    width: parent.width
                    height: Math.max(Math.min(aoiListCol.implicitHeight, 166), freeHeight)
                    contentWidth: width
                    contentHeight: aoiListCol.implicitHeight
                    clip: true
                    boundsBehavior: Flickable.StopAtBounds

                    Column {
                        id: aoiListCol
                        width: parent.width
                        spacing: Theme.sp1 + 2

                        Repeater {
                            model: root.vm.aois
                            delegate: Rectangle {
                                id: aoiCard
                                required property int index
                                required property var modelData
                                readonly property bool selected: root.vm.selectedAoiId === modelData.id

                                width: aoiListCol.width
                                height: 48
                                radius: Theme.rMd
                                color: selected ? Theme.primarySubtle : (cardHover.hovered ? Theme.bgHover : Theme.bgSurface)
                                border.width: 1
                                border.color: selected ? Theme.primaryBorder : Theme.borderDefault

                                HoverHandler { id: cardHover; cursorShape: Qt.PointingHandCursor }
                                TapHandler { onTapped: root.vm.selectAoi(aoiCard.modelData.id) }

                                RowLayout {
                                    anchors.fill: parent
                                    anchors.leftMargin: aoiLibrarySection.cardPadX
                                    anchors.rightMargin: aoiLibrarySection.cardPadX
                                    spacing: Theme.sp2

                                    Rectangle {
                                        Layout.preferredWidth: 10
                                        Layout.preferredHeight: 10
                                        radius: height / 2
                                        color: aoiCard.modelData.color
                                    }

                                    Column {
                                        Layout.fillWidth: true
                                        spacing: 2
                                        RowLayout {
                                            width: parent.width
                                            spacing: Theme.sp1
                                            Text {
                                                Layout.fillWidth: true
                                                text: aoiCard.modelData.name
                                                elide: Text.ElideRight
                                                color: aoiCard.selected ? Theme.primary : Theme.textPrimary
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

                                    // Kind (YOLO / Photo / …): its own column across both lines,
                                    // the same width in every card so the badges line up.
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
                                }
                            }
                        }
                    }
                }
            }
        ]

        // Dense settings tray: version on one row, a two-line read-out of the current
        // fixation, then the actions in two 30 px rows.
        inspectorControls: [
            // Mapping version: label, picker and delete on one row
            RowLayout {
                id: versionSection
                width: parent ? parent.width : 288
                spacing: Theme.sp2

                Text {
                    text: qsTr("Mapping version")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Font.DemiBold
                }

                Item {
                    Layout.fillWidth: true
                    implicitWidth: versionSelect.implicitWidth
                    implicitHeight: versionSelect.implicitHeight

                    Select {
                        id: versionSelect
                        anchors.fill: parent
                        size: "sm"
                        menuAlign: "right"
                        menuMinWidth: 240
                        model: root.vm.versionOptions
                        currentIndex: root.vm.selectedVersionIndex
                        placeholderText: qsTr("No mapping versions")
                        enabled: root.vm.versionOptions.length > 0
                        onActivated: (idx) => {
                            const opts = root.vm.versionOptions
                            if (idx >= 0 && idx < opts.length)
                                root.vm.selectVersion(opts[idx].value)
                        }
                    }

                    // A disabled Select takes no clicks: a tap explains the missing mapping version.
                    TapHandler {
                        enabled: !versionSelect.enabled
                        onTapped: root.vm.explainVersionLocked()
                    }
                }

                // Two-step inline delete (checklist 3.1): the first click arms, the second deletes.
                InlineDeleteButton {
                    id: versionDelete
                    Layout.alignment: Qt.AlignVCenter
                    tooltip: qsTr("Delete selected version")
                    enabled: root.vm.canDeleteSelectedVersion
                    onConfirmed: {
                        deleteBurst.burstFrom(versionDelete)
                        root.vm.deleteSelectedVersion()
                    }
                }
            },

            // Fixation manual review controls
            Column {
                id: reviewControlsSection
                width: parent ? parent.width : 288
                spacing: wb.controlSpacing

                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("AOI review")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        font.weight: Font.DemiBold
                    }
                    // Drafts that still have to be run; the footer shows the count.
                    Button {
                        visible: root.vm.stagedDrafts.length > 0
                        text: qsTr("Apply")
                        variant: "ghost"
                        size: "sm"
                        fixedHeight: 22
                        onClicked: root.vm.applyCorrections()
                    }
                    Badge {
                        text: !root.vm.hasCurrentFixation ? qsTr("None")
                              : root.vm.currentFixation.manual ? qsTr("Manual")
                              : root.vm.currentFixation.needsReview ? qsTr("Needs review")
                              : !root.vm.currentFixation.matched ? qsTr("Unmapped")
                              : qsTr("OK")
                        tone: !root.vm.hasCurrentFixation ? "neutral"
                              : root.vm.currentFixation.manual ? "info"
                              : root.vm.currentFixation.needsReview ? "warning"
                              : !root.vm.currentFixation.matched ? "neutral"
                              : "success"
                    }
                }

                // Current fixation in two lines: the AOI and the fixation, then why it
                // needs a check (or the AOI in effect when it differs) and the score.
                Rectangle {
                    width: parent.width
                    height: fixationInfo.implicitHeight + 2 * 6
                    radius: Theme.rMd
                    color: Theme.bgSurface
                    border.width: 1
                    border.color: Theme.borderDefault

                    Column {
                        id: fixationInfo
                        x: Theme.sp2 + 2
                        y: 6
                        width: parent.width - 2 * (Theme.sp2 + 2)
                        spacing: 2

                        RowLayout {
                            width: parent.width
                            spacing: 6
                            Rectangle {
                                width: 8
                                height: 8
                                radius: height / 2
                                color: root.vm.currentAoi.color || Theme.borderStrong
                            }
                            Text {
                                Layout.fillWidth: true
                                text: root.vm.currentAoi.name || qsTr("Not selected")
                                elide: Text.ElideRight
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                                font.weight: Font.DemiBold
                            }
                            Text {
                                text: root.vm.currentFixation.displayId + " · " + root.vm.currentFixation.frameRangeText
                                color: Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                                font.features: { "tnum": 1 }
                            }
                        }

                        RowLayout {
                            width: parent.width
                            spacing: 6
                            Text {
                                id: reviewReasonText
                                Layout.fillWidth: true
                                readonly property bool differs: root.vm.currentFixation.aoiName !== undefined
                                    && root.vm.currentFixation.aoiName !== ""
                                    && root.vm.currentFixation.aoiName !== (root.vm.currentAoi.name || "")
                                text: differs ? qsTr("In effect: %1").arg(root.vm.currentFixation.aoiName)
                                              : (root.vm.currentFixation.reviewReason || "")
                                elide: Text.ElideRight
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                                HoverHandler { id: reviewReasonHover }
                                Tooltip {
                                    target: reviewReasonText
                                    text: reviewReasonText.text
                                    shown: reviewReasonHover.hovered && reviewReasonText.truncated
                                    fitBounds: reviewControlsSection
                                }
                            }
                            Text {
                                text: root.vm.currentFixation.confidenceLabel + " · " + root.vm.currentFixation.scoreText
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                                font.features: { "tnum": 1 }
                            }
                        }
                    }
                }

                Column {
                    id: reviewActionRows
                    width: parent.width
                    spacing: wb.controlSpacing

                    // Accept this fixation's AOI, next to the step to the next low-confidence one
                    // (its range sits on top). The colour is the "confirmed" status colour, and the
                    // label names the AOI, so it is not read as "Confirm review complete" below.
                    RowLayout {
                        id: primaryActions
                        width: parent.width
                        spacing: Theme.sp2

                        Button {
                            id: confirmAoiButton
                            objectName: "confirmAoiButton"
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1
                            Layout.alignment: Qt.AlignBottom
                            fixedHeight: 60
                            size: "sm"
                            labelPixelSize: Theme.fsBody + 1
                            iconSpacing: 4
                            icon: "check-circle"
                            text: qsTr("Confirm AOI")
                            // Always the confidence green, so it reads as "accept" next to the red Delete.
                            variant: "success"
                            successColor: root.vm.confirmColor
                            enabled: root.vm.canConfirmCurrentFixation
                            blocked: root.vm.confirmCurrentFixationBlocked
                            onClicked: {
                                if (!blocked)
                                    confirmBurst.burstFrom(confirmAoiButton, 18)
                                root.vm.confirmCurrentFixation()
                            }
                        }

                        // Previous / next low-confidence fixation, with their range above them.
                        // The header's LOW CONF count shows at once what a new range changes.
                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1.6
                            Layout.alignment: Qt.AlignBottom
                            spacing: 2

                        // Small grey caption above the yellow block, at its top-left.
                        Text {
                            objectName: "lowConfCaption"
                            Layout.alignment: Qt.AlignLeft
                            leftPadding: 2
                            text: qsTr("Low conf")
                            color: Theme.textMuted
                            font.pixelSize: 10
                        }

                        RangeActionButton {
                            id: lowConfControl
                            Layout.fillWidth: true
                            Layout.preferredHeight: 60
                            leadingChevron: "left"
                            actionChevron: "right"
                            leadingTooltip: qsTr("Previous low-confidence fixation (%1 in range)").arg(root.vm.lowConfidenceCount)
                            actionTooltip: qsTr("Next low-confidence fixation (%1 in range)").arg(root.vm.lowConfidenceCount)
                            tooltip: qsTr("Checks scores within this distance of each method's match cutoff")
                            value: root.vm.reviewRange
                            from: root.vm.reviewRangeMin
                            to: root.vm.reviewRangeMax
                            rangeEnabled: root.vm.reviewRangeAvailable
                            leadingEnabled: root.vm.lowConfidenceCount > 0
                            actionEnabled: root.vm.lowConfidenceCount > 0
                            onValueModified: (v) => root.vm.setReviewRange(v)
                            onLeadingClicked: root.vm.previousLowConfidenceFixation()
                            onClicked: root.vm.nextLowConfidenceFixation()
                        }
                        }
                    }

                    // Corrections
                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp2

                        Button {
                            id: deleteAoiButton
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1
                            text: qsTr("Delete AOI")
                            icon: "trash"
                            size: "sm"
                            fixedHeight: 36
                            labelPixelSize: Theme.fsBody + 1
                            // Destructive but not the main action: outline, so Confirm stays the strongest button.
                            variant: "danger-outline"
                            enabled: root.vm.canReviewAction
                            blocked: root.vm.reviewActionBlocked
                            onClicked: {
                                if (!blocked)
                                    removeBurst.burstFrom(deleteAoiButton, 18)
                                root.vm.unassignCurrent()
                            }
                        }
                        Button {
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1
                            text: qsTr("Restore auto")
                            icon: "refresh"
                            variant: "secondary"
                            size: "sm"
                            fixedHeight: 36
                            labelPixelSize: Theme.fsBody + 1
                            enabled: root.vm.canReviewAction
                            blocked: root.vm.reviewActionBlocked
                            onClicked: root.vm.restoreAuto()
                        }
                    }
                }
            }
        ]

        // Pinned footer: Recording-level Review completion
        inspectorFooter: Item {
            y: Theme.sp2
            width: wb.inspectorWidth - 1
            height: footerCol.implicitHeight
            Column {
                id: footerCol
                x: Theme.sp4
                width: parent.width - 2 * Theme.sp4
                spacing: Theme.sp2

                Item {
                    id: publishReviewButton
                    width: parent.width
                    height: finishButton.height

                    Button {
                        id: finishButton
                        objectName: "finishReviewButton"
                        width: parent.width
                        visible: root.vm.reviewState !== "complete"
                        text: root.vm.reviewState === "saving" ? qsTr("Saving review…")
                            : root.vm.reviewState === "changed" ? qsTr("Confirm new edits")
                            : qsTr("Confirm review complete")
                        variant: root.reviewReadyToFinish || loading ? "primary" : "secondary"
                        loading: root.vm.reviewState === "saving"
                        enabled: root.vm.canPublishReview || loading
                        blocked: root.vm.publishReviewBlocked
                        onClicked: root.vm.confirmReviewComplete()
                    }

                    // Finished: settled recessed button state in place of the action button.
                    Rectangle {
                        objectName: "reviewCompleteStatus"
                        anchors.fill: parent
                        visible: root.vm.reviewState === "complete"
                        radius: Theme.rMd
                        color: "#E8ECEF"
                        border.width: 1
                        border.color: "#D3D8DF"
                        Accessible.role: Accessible.StaticText
                        Accessible.name: reviewCompleteText.text

                        // Subtle inner top bevel to read as a pressed, locked state.
                        Rectangle {
                            anchors.top: parent.top
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.margins: 1
                            height: 1
                            radius: Theme.rMd
                            color: Qt.rgba(15 / 255, 23 / 255, 42 / 255, 0.06)
                        }

                        Row {
                            anchors.centerIn: parent
                            spacing: Theme.sp2
                            Rectangle {
                                anchors.verticalCenter: parent.verticalCenter
                                width: 16
                                height: 16
                                radius: 8
                                color: Theme.success
                                Icon {
                                    anchors.centerIn: parent
                                    name: "check"
                                    size: 10
                                    color: Theme.textOnPrimary
                                }
                            }
                            Text {
                                id: reviewCompleteText
                                anchors.verticalCenter: parent.verticalCenter
                                text: qsTr("Review complete")
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsControl
                                font.weight: Theme.weightSemibold
                            }
                        }
                    }
                }
                RowLayout {
                    width: parent.width
                    visible: root.vm.publishErrorText !== ""
                    spacing: 6
                    Icon {
                        Layout.alignment: Qt.AlignTop
                        Layout.topMargin: 2
                        name: "alert"
                        size: 13
                        color: Theme.danger
                    }
                    Text {
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                        text: root.vm.publishErrorText === "" ? "" : qsTr("Review was not completed: %1").arg(root.vm.publishErrorText)
                        textFormat: Text.PlainText
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }
                Text {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: root.vm.publishHintText
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
            }
        }
    }

    // A press anywhere else ends typing in the range field, so the number keys assign AOIs again.
    Item {
        anchors.fill: parent
        z: 30
        PointHandler {
            onActiveChanged: if (active) lowConfControl.releaseOutside(point.scenePosition)
        }
    }

    // Particle burst for the inline version delete. Page level, so it outlives the control.
    DeleteBurst {
        id: deleteBurst
        anchors.fill: parent
        z: 20
    }
    // Bursts for the two review actions, tinted like their buttons.
    ScatterBurst {
        id: confirmBurst
        anchors.fill: parent
        z: 20
        dotColors: ["#2E7D52", "#4FA874", "#7CC29A", "#A9D8BD", "#3D6A8C"]
    }
    ScatterBurst {
        id: removeBurst
        anchors.fill: parent
        z: 20
        dotColors: ["#B42318", "#D65A4F", "#E88B82", "#F2B8B2", "#374151"]
    }

    // Onboarding tour anchors (app/viewmodels/guide/aoi_review.py).
    GuideTarget { key: "aoiReview.version"; target: versionSelect }
    GuideTarget { key: "aoiReview.kpis"; target: headerKpiRow }
    GuideTarget { key: "aoiReview.nav"; target: reviewToolbar }
    GuideTarget { key: "aoiReview.timeline"; target: reviewTimeline }
    GuideTarget { key: "aoiReview.targetAoi"; target: aoiLibrarySection }
    GuideTarget { key: "aoiReview.actions"; target: reviewActionRows }
    GuideTarget { key: "aoiReview.staged"; target: reviewControlsSection }
    GuideTarget { key: "aoiReview.publish"; target: publishReviewButton }

    GuardHint {
        vm: root.vm
        target: ({ "no_mapping_version": versionSelect, "no_aois_defined": aoiLibrarySection, "no_target_aoi": aoiLibrarySection })[root.vm.guardKey] || null
        placement: "left"
    }
}

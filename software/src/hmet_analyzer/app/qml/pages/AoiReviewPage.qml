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
    readonly property bool reviewReadyToFinish: vm.canPublishReview && !vm.publishReviewBlocked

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
            Row {
                id: headerKpiRow
                anchors.verticalCenter: parent ? parent.verticalCenter : undefined
                spacing: Theme.sp3
                Column {
                    spacing: 1
                    Text { text: qsTr("VERSION"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold }
                    Text { text: root.vm.mappingVersionText; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsControl; font.weight: Theme.weightSemibold }
                }
                Column {
                    spacing: 1
                    Text { text: qsTr("FIXATIONS"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold }
                    Text { text: String(root.vm.fixationCount); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsControl; font.weight: Theme.weightSemibold; font.features: { "tnum": 1 } }
                }
                Column {
                    spacing: 1
                    Text { text: qsTr("LOW CONF"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold }
                    Text {
                        text: String(root.vm.lowConfidenceCount)
                        color: root.vm.lowConfidenceCount > 0 ? Theme.warning : Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsControl
                        font.weight: Theme.weightSemibold
                        font.features: { "tnum": 1 }
                    }
                }
            },
            Button {
                text: qsTr("AOI Define")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.openDefine()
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
                    width: 200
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
                    text: qsTr("Mapping masks")
                    checked: root.vm.showMappingMasks
                    onToggled: root.vm.toggleMappingMasks()
                }

                Button {
                    text: qsTr("‹ Prev")
                    variant: "secondary"
                    size: "sm"
                    enabled: root.vm.selectedFixationIndex > 0
                    onClicked: root.vm.prevFixation()
                }
                Button {
                    text: qsTr("Next ›")
                    variant: "secondary"
                    size: "sm"
                    enabled: root.vm.selectedFixationIndex >= 0 && root.vm.selectedFixationIndex + 1 < root.vm.fixationCount
                    onClicked: root.vm.nextFixation()
                }
                Button {
                    text: qsTr("Next low-conf")
                    variant: "secondary"
                    size: "sm"
                    enabled: root.vm.lowConfidenceCount > 0
                    onClicked: root.vm.nextLowConfidenceFixation()
                }
            }

            VideoStage {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 220
                overlayLabel: root.vm.overlayLabel
                overlayMeta: root.vm.overlayMeta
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
                lanes: root.vm.timelineLanes
                legend: root.vm.reviewTimelineLegend
                nameWidth: 88
                laneHeight: 22
                duration: root.vm.durationSeconds
                position: root.vm.currentTimeSeconds
                defaultSpan: 10
                onSeekRequested: (seconds) => root.vm.seekSeconds(seconds)
            }
        }

        // Right inspector: 1) AOI Library, 2) Mapping Version, 3) Fixation Review Controls
        inspector: [
            // Section 1: AOI library (selectable cards, matching AOI Define)
            Column {
                id: aoiLibrarySection
                width: parent ? parent.width : 288
                spacing: Theme.sp2

                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Text {
                        Layout.fillWidth: true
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
                    Badge { text: String(root.vm.aois.length); tone: "neutral" }
                }

                Text {
                    visible: root.vm.aois.length === 0
                    width: parent.width
                    text: qsTr("No AOIs defined for this project.")
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }

                Flickable {
                    visible: root.vm.aois.length > 0
                    width: parent.width
                    height: Math.min(aoiListCol.implicitHeight, 166)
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
                                height: 46
                                radius: Theme.rMd
                                color: selected ? Theme.primarySubtle : (cardHover.hovered ? Theme.bgHover : Theme.bgSurface)
                                border.width: 1
                                border.color: selected ? Theme.primaryBorder : Theme.borderDefault

                                HoverHandler { id: cardHover; cursorShape: Qt.PointingHandCursor }
                                TapHandler { onTapped: root.vm.selectAoi(aoiCard.modelData.id) }

                                RowLayout {
                                    anchors.fill: parent
                                    anchors.leftMargin: Theme.sp2
                                    anchors.rightMargin: Theme.sp2
                                    spacing: Theme.sp2

                                    Rectangle {
                                        width: 10
                                        height: 10
                                        radius: 5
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
                                                color: aoiCard.selected ? Theme.primary : Theme.textPrimary
                                                font.family: Theme.fontFamily
                                                font.pixelSize: Theme.fsLabel
                                                font.weight: Font.DemiBold
                                            }
                                            Rectangle {
                                                visible: aoiCard.index < 9
                                                width: keyLabel.implicitWidth + 8
                                                height: 16
                                                radius: 4
                                                color: aoiCard.selected ? Theme.primary : Theme.bgSubtle
                                                Text {
                                                    id: keyLabel
                                                    anchors.centerIn: parent
                                                    text: String(aoiCard.index + 1)
                                                    color: aoiCard.selected ? Theme.textOnPrimary : Theme.textMuted
                                                    font.family: Theme.fontFamily
                                                    font.pixelSize: 10
                                                    font.weight: Font.DemiBold
                                                    font.features: { "tnum": 1 }
                                                }
                                            }
                                            Badge { text: aoiCard.modelData.tag; tone: "info" }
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
                                }
                            }
                        }
                    }
                }
            },

            Rectangle { width: parent ? parent.width : 288; height: 1; color: Theme.borderDefault },

            // Section 2: Compact Mapping version switcher
            Column {
                width: parent ? parent.width : 288
                spacing: Theme.sp2

                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("Mapping version")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                    Badge {
                        visible: root.vm.versionStatusText !== ""
                        text: root.vm.versionStatusText
                        tone: root.vm.versionStatusText.toLowerCase() === "published" ? "success" : "neutral"
                    }
                }

                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2

                    Item {
                        Layout.fillWidth: true
                        implicitWidth: versionSelect.implicitWidth
                        implicitHeight: versionSelect.implicitHeight

                        Select {
                            id: versionSelect
                            anchors.fill: parent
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
                }

                Button {
                    text: qsTr("Manage versions…")
                    icon: "folder"
                    variant: "ghost"
                    size: "sm"
                    onClicked: root.vm.manageVersions()
                }
            },

            Rectangle { width: parent ? parent.width : 288; height: 1; color: Theme.borderDefault },

            // Section 3: Fixation manual review controls
            Column {
                id: reviewControlsSection
                width: parent ? parent.width : 288
                spacing: Theme.sp2

                RowLayout {
                    width: parent.width
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("AOI review")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                    Badge {
                        text: !root.vm.hasCurrentFixation ? qsTr("None")
                              : root.vm.currentFixation.manual ? qsTr("Manual")
                              : root.vm.currentFixation.needsReview ? qsTr("Needs review")
                              : qsTr("OK")
                        tone: !root.vm.hasCurrentFixation ? "neutral"
                              : root.vm.currentFixation.manual ? "info"
                              : root.vm.currentFixation.needsReview ? "warning"
                              : "success"
                    }
                }

                Card {
                    width: parent.width
                    Column {
                        width: parent.width
                        spacing: Theme.sp2

                        RowLayout {
                            width: parent.width
                            spacing: Theme.sp3

                            Column {
                                Layout.fillWidth: true
                                Layout.preferredWidth: 1
                                spacing: 2
                                Text {
                                    text: qsTr("TARGET AOI")
                                    color: Theme.textMuted
                                    font.family: Theme.fontFamily
                                    font.pixelSize: 10
                                    font.weight: Font.DemiBold
                                }
                                RowLayout {
                                    width: parent.width
                                    spacing: 6
                                    Rectangle {
                                        width: 8
                                        height: 8
                                        radius: 4
                                        color: root.vm.currentAoi.color || "#CBD5E1"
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
                                }
                            }

                            Column {
                                Layout.fillWidth: true
                                Layout.preferredWidth: 1
                                spacing: 2
                                Text {
                                    width: parent.width
                                    horizontalAlignment: Text.AlignRight
                                    text: qsTr("CURRENT FIXATION")
                                    color: Theme.textMuted
                                    font.family: Theme.fontFamily
                                    font.pixelSize: 10
                                    font.weight: Font.DemiBold
                                }
                                Text {
                                    width: parent.width
                                    horizontalAlignment: Text.AlignRight
                                    text: root.vm.currentFixation.displayId + " · " + root.vm.currentFixation.frameRangeText
                                    elide: Text.ElideRight
                                    color: Theme.textPrimary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsLabel
                                    font.weight: Font.DemiBold
                                    font.features: { "tnum": 1 }
                                }
                            }
                        }

                        Rectangle {
                            width: parent.width
                            height: 1
                            color: Theme.borderDefault
                        }

                        RowLayout {
                            width: parent.width
                            spacing: Theme.sp2
                            Text {
                                text: qsTr("Effective")
                                color: Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                            }
                            Text {
                                Layout.fillWidth: true
                                text: root.vm.currentFixation.aoiName
                                elide: Text.ElideRight
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                                font.weight: Font.DemiBold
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

                // Primary review actions
                RowLayout {
                    id: primaryActions
                    width: parent.width
                    spacing: Theme.sp2

                    Button {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        text: qsTr("Confirm")
                        // One primary per screen: the per-fixation Confirm leads until the
                        // review can be finished, then "Confirm review complete" takes over.
                        variant: root.reviewReadyToFinish ? "secondary" : "primary"
                        enabled: root.vm.canConfirmCurrentFixation
                        blocked: root.vm.confirmCurrentFixationBlocked
                        onClicked: root.vm.confirmCurrentFixation()
                    }
                    Button {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        text: qsTr("Delete AOI")
                        variant: "danger"
                        enabled: root.vm.canReviewAction
                        blocked: root.vm.reviewActionBlocked
                        onClicked: root.vm.unassignCurrent()
                    }
                }

                // Secondary subtle actions
                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2

                    Button {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        Layout.minimumWidth: 0
                        text: qsTr("Non-fixation")
                        variant: "secondary"
                        size: "sm"
                        enabled: root.vm.canReviewAction
                        blocked: root.vm.reviewActionBlocked
                        onClicked: root.vm.markNotFixation()
                    }
                    Button {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        Layout.minimumWidth: 0
                        text: qsTr("Restore auto")
                        variant: "secondary"
                        size: "sm"
                        enabled: root.vm.canReviewAction
                        blocked: root.vm.reviewActionBlocked
                        onClicked: root.vm.restoreAuto()
                    }
                }

                // Compact staged indicator (visible only when pending drafts exist)
                RowLayout {
                    visible: root.vm.stagedCount > 0
                    width: parent.width
                    spacing: Theme.sp2

                    StatusDot { status: "ready" }
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("Staged %1 changes").arg(root.vm.stagedCount)
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                        font.features: { "tnum": 1 }
                    }
                    Button {
                        visible: root.vm.stagedDrafts.length > 0
                        text: qsTr("Apply")
                        variant: "ghost"
                        size: "sm"
                        onClicked: root.vm.applyCorrections()
                    }
                }
            }
        ]

        // Pinned footer: Recording-level Review completion
        inspectorFooter: Item {
            y: Theme.sp3
            width: wb.inspectorWidth - 1
            height: footerCol.implicitHeight
            Column {
                id: footerCol
                x: Theme.sp4
                width: parent.width - 2 * Theme.sp4
                spacing: Theme.sp2

                Button {
                    id: publishReviewButton
                    width: parent.width
                    text: qsTr("Confirm review complete")
                    variant: root.reviewReadyToFinish ? "primary" : "secondary"
                    enabled: root.vm.canPublishReview
                    blocked: root.vm.publishReviewBlocked
                    onClicked: root.vm.confirmReviewComplete()
                }
                Text {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: root.vm.stagedCount > 0
                          ? qsTr("%1 staged · unedited fixations keep auto mapping").arg(root.vm.stagedCount)
                          : qsTr("Unedited fixations keep automatic AOI mapping")
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
            }
        }
    }

    // Particle burst for the inline version delete. Page level, so it outlives the control.
    DeleteBurst {
        id: deleteBurst
        anchors.fill: parent
        z: 20
    }

    // Onboarding tour anchors (app/viewmodels/guide/aoi_review.py).
    GuideTarget { key: "aoiReview.version"; target: versionSelect }
    GuideTarget { key: "aoiReview.kpis"; target: headerKpiRow }
    GuideTarget { key: "aoiReview.nav"; target: reviewToolbar }
    GuideTarget { key: "aoiReview.timeline"; target: reviewTimeline }
    GuideTarget { key: "aoiReview.targetAoi"; target: aoiLibrarySection }
    GuideTarget { key: "aoiReview.actions"; target: primaryActions }
    GuideTarget { key: "aoiReview.staged"; target: reviewControlsSection }
    GuideTarget { key: "aoiReview.publish"; target: publishReviewButton }

    GuardHint {
        vm: root.vm
        target: ({ "no_mapping_version": versionSelect, "no_aois_defined": aoiLibrarySection, "no_target_aoi": aoiLibrarySection })[root.vm.guardKey] || null
        placement: "left"
    }
}

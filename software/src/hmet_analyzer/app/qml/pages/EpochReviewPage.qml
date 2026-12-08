import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components
import "templates" as Templates

// Workbench page 10 (Epoch › Review): dual scene video + GPS context verification
// of auto-computed geofence intervals and manual backup intervals before publishing.
Item {
    id: root

    required property var vm
    // Every interval is confirmed: "Confirm & Publish" becomes the screen's one primary.
    readonly property bool reviewReadyToPublish: !vm.isFinalized && vm.totalIntervalCount > 0
        && vm.confirmedIntervalCount >= vm.totalIntervalCount
    property int activeTab: 2

    function formatClock(sec) {
        const s = Math.max(0, Number(sec || 0))
        const mins = Math.floor(s / 60)
        const rem = s - mins * 60
        const whole = Math.floor(rem)
        const ms = Math.round((rem - whole) * 1000)
        const mm = (mins < 10 ? "0" : "") + mins
        const ss = (whole < 10 ? "0" : "") + whole
        const mmm = ms < 10 ? ("00" + ms) : (ms < 100 ? ("0" + ms) : ("" + ms))
        return mm + ":" + ss + "." + mmm
    }

    function optionIndexForValue(opts, targetVal) {
        if (!opts || !opts.length)
            return -1
        for (let i = 0; i < opts.length; ++i) {
            if (String(opts[i].value || "") === String(targetVal || ""))
                return i
        }
        return -1
    }

    Shortcut { sequence: "Space"; enabled: root.vm.pageVisible && root.activeTab === 2; onActivated: root.vm.togglePlayPause() }
    Shortcut { sequence: "Left"; enabled: root.vm.pageVisible && root.activeTab === 2; onActivated: root.vm.stepFrames(-1) }
    Shortcut { sequence: "Right"; enabled: root.vm.pageVisible && root.activeTab === 2; onActivated: root.vm.stepFrames(1) }
    Shortcut { sequence: "Shift+Left"; enabled: root.vm.pageVisible && root.activeTab === 2; onActivated: root.vm.stepFrames(-10) }
    Shortcut { sequence: "Shift+Right"; enabled: root.vm.pageVisible && root.activeTab === 2; onActivated: root.vm.stepFrames(10) }
    Shortcut { sequence: "Up"; enabled: root.vm.pageVisible && root.activeTab === 2; onActivated: root.vm.prevInterval() }
    Shortcut { sequence: "Down"; enabled: root.vm.pageVisible && root.activeTab === 2; onActivated: root.vm.nextInterval() }
    Shortcut { sequence: "1"; enabled: root.vm.pageVisible && root.activeTab === 2 && root.vm.hasSelectedInterval; onActivated: root.vm.jumpToBoundary("start") }
    Shortcut { sequence: "2"; enabled: root.vm.pageVisible && root.activeTab === 2 && root.vm.hasSelectedInterval; onActivated: root.vm.jumpToBoundary("mid") }
    Shortcut { sequence: "3"; enabled: root.vm.pageVisible && root.activeTab === 2 && root.vm.hasSelectedInterval; onActivated: root.vm.jumpToBoundary("end") }
    Shortcut { sequence: "I"; enabled: root.vm.pageVisible && root.activeTab === 2 && root.vm.hasSelectedInterval; onActivated: root.vm.captureStartFromCurrent() }
    Shortcut { sequence: "O"; enabled: root.vm.pageVisible && root.activeTab === 2 && root.vm.hasSelectedInterval; onActivated: root.vm.captureEndFromCurrent() }
    Shortcut { sequence: "Return"; enabled: root.vm.pageVisible && root.activeTab === 2 && root.vm.hasSelectedInterval && !root.vm.isFinalized; onActivated: root.vm.confirmAndNext() }
    Shortcut { sequence: "Delete"; enabled: root.vm.pageVisible && root.activeTab === 2 && root.vm.hasSelectedInterval && !root.vm.isFinalized; onActivated: root.vm.deleteSelectedInterval() }

    Templates.WorkbenchPage {
        id: wb
        anchors.fill: parent
        title: qsTr("Epoch Review")
        subtitle: qsTr("Verify GPS auto-computed and manual epoch intervals against scene video & GPS before publishing")
        showRecords: root.activeTab === 2
        // Same width as the Frame and GPS tabs, so switching tabs does not move the layout.
        inspectorWidth: root.activeTab === 2 ? Theme.inspectorW : 0


        headerActions: RowLayout {
            // One row, every item centred on the same line.
            anchors.verticalCenter: parent ? parent.verticalCenter : undefined
            spacing: Theme.sp2

            HeaderStats {
                visible: root.activeTab === 2
                Layout.leftMargin: Theme.sp2
                Layout.rightMargin: Theme.sp2
                items: [
                    {
                        label: qsTr("STATUS"),
                        value: root.vm.isFinalized ? qsTr("Published") : qsTr("Draft"),
                        tone: root.vm.isFinalized ? "success" : ""
                    },
                    {
                        label: qsTr("REVIEWED"),
                        value: root.vm.confirmedIntervalCount + " / " + root.vm.totalIntervalCount,
                        tone: "primary"
                    },
                    {
                        label: qsTr("FLAGGED"),
                        value: root.vm.flaggedIntervalCount,
                        tone: root.vm.flaggedIntervalCount > 0 ? "warning" : ""
                    }
                ]
            }
            Button {
                visible: root.activeTab === 2
                text: qsTr("← GPS Epoch")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.openGpsEpoch()
            }
            Button {
                text: qsTr("Manage versions…")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.manageVersions()
            }
        }

        records: RecordList {
            anchors.fill: parent
            model: root.vm.recordings
            currentIndex: root.vm.selectedRecordingIndex
            multiSelect: false
            onActivated: (idx) => root.vm.activateRecording(idx)
        }

        stage: Item {
            anchors.fill: parent

            ColumnLayout {
                id: reviewStage
                anchors.fill: parent
                visible: root.activeTab === 2
                spacing: Theme.sp2

                // Top Review Toolbar
                Flow {
                    Layout.fillWidth: true
                    spacing: Theme.sp2

                    Select {
                        width: 176
                        model: root.vm.eventRunOptions
                        currentIndex: root.optionIndexForValue(root.vm.eventRunOptions, root.vm.selectedEventRunId)
                        placeholderText: qsTr("Video source")
                        onActivated: (idx) => {
                            const opts = root.vm.eventRunOptions
                            if (idx >= 0 && idx < opts.length)
                                root.vm.selectEventRun(opts[idx].value)
                        }
                    }

                    // Filter pill bar
                    Rectangle {
                        id: filterBar
                        height: 30
                        radius: Theme.rSm
                        color: Theme.bgSurface
                        border.width: 1
                        border.color: Theme.borderDefault
                        implicitWidth: filterRow.implicitWidth + 8

                        Row {
                            id: filterRow
                            anchors.centerIn: parent
                            spacing: 2

                            Repeater {
                                model: [
                                    { key: "all", label: qsTr("All (%1)").arg(root.vm.filterCounts.all || 0) },
                                    { key: "unreviewed", label: qsTr("Unreviewed (%1)").arg(root.vm.filterCounts.unreviewed || 0) },
                                    { key: "gps", label: qsTr("GPS (%1)").arg(root.vm.filterCounts.gps || 0) },
                                    { key: "manual", label: qsTr("Manual (%1)").arg(root.vm.filterCounts.manual || 0) },
                                    { key: "flagged", label: qsTr("Flagged (%1)").arg(root.vm.filterCounts.flagged || 0) }
                                ]
                                delegate: Rectangle {
                                    required property var modelData
                                    readonly property bool act: root.vm.reviewFilter === modelData.key
                                    height: 24
                                    radius: Theme.rSm
                                    implicitWidth: fltTxt.implicitWidth + 12
                                    color: act ? Theme.primarySubtle : (fltHover.hovered ? Theme.bgSubtle : "transparent")
                                    border.width: 1
                                    border.color: act ? Theme.primaryBorder : "transparent"
                                    Text {
                                        id: fltTxt
                                        anchors.centerIn: parent
                                        text: modelData.label
                                        color: act ? Theme.primary : Theme.textSecondary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsCaption
                                        font.weight: act ? Font.DemiBold : Font.Medium
                                    }
                                    HoverHandler { id: fltHover }
                                    TapHandler { onTapped: root.vm.setReviewFilter(modelData.key) }
                                }
                            }
                        }
                    }

                    Button {
                        text: qsTr("‹ Prev")
                        variant: "secondary"
                        size: "sm"
                        enabled: root.vm.selectedIntervalIndex > 0
                        onClicked: root.vm.prevInterval()
                    }
                    Button {
                        text: qsTr("Next ›")
                        variant: "secondary"
                        size: "sm"
                        enabled: root.vm.selectedIntervalIndex >= 0 && root.vm.selectedIntervalIndex + 1 < root.vm.reviewIntervals.length
                        onClicked: root.vm.nextInterval()
                    }
                    Button {
                        text: qsTr("Next unreviewed")
                        variant: "secondary"
                        size: "sm"
                        enabled: (root.vm.filterCounts.unreviewed || 0) > 0
                        onClicked: root.vm.nextUnreviewedInterval()
                    }

                    Chip {
                        text: qsTr("Gaze")
                        icon: "target"
                        checked: root.vm.showGaze
                        onToggled: root.vm.toggleGaze()
                    }
                    Chip {
                        text: qsTr("GPS Map")
                        icon: "flag"
                        checked: root.vm.showGpsMap
                        onToggled: root.vm.toggleGpsMap()
                    }
                }

                    // Dual-Verification Split Viewport + Empty-State Guidance
                    Rectangle {
                        id: emptyStage
                        visible: root.vm.totalIntervalCount === 0
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.minimumHeight: 240
                        radius: Theme.rLg
                        color: Theme.bgSurface
                        border.width: 1
                        border.color: Theme.borderDefault

                        Rectangle {
                            anchors.centerIn: parent
                            width: Math.min(parent.width - 48, 520)
                            height: emptyCol.implicitHeight + 48
                            radius: Theme.rLg
                            color: Theme.bgSurface
                            border.width: 1
                            border.color: Theme.borderDefault

                            Column {
                                id: emptyCol
                                anchors.centerIn: parent
                                width: parent.width - 48
                                spacing: Theme.sp3

                                Row {
                                    spacing: Theme.sp2
                                    Rectangle {
                                        width: 32; height: 32; radius: height / 2
                                        color: Theme.bgSubtle; border.width: 1; border.color: Theme.borderDefault
                                        Icon { anchors.centerIn: parent; name: "alert"; size: 16; color: Theme.warning }
                                    }
                                    Text {
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: qsTr("No Epoch Intervals to Review Yet")
                                        color: Theme.textPrimary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsCardTitle
                                        font.weight: Font.DemiBold
                                    }
                                }

                                Text {
                                    width: parent.width
                                    wrapMode: Text.WordWrap
                                    lineHeight: 1.45
                                    text: qsTr("The selected recording has no saved or GPS-computed epoch intervals yet. Compute epochs from your geofences in GPS Epoch (or add manual labels in Labels) before reviewing here, or pick another recording on the left.")
                                    color: Theme.textSecondary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsLabel
                                }

                                Row {
                                    spacing: Theme.sp2
                                    Button {
                                        text: qsTr("Go to GPS Epoch")
                                        variant: "primary"
                                        onClicked: root.vm.openGpsEpoch()
                                    }
                                    Button {
                                        text: qsTr("Go to Labels")
                                        variant: "secondary"
                                        onClicked: root.vm.openEpochLabels()
                                    }
                                }
                            }
                        }
                    }

                    // Dual-Verification Split Viewport: Scene Video + Boundary Jump | Synchronized GPS Map
                    RowLayout {
                        visible: root.vm.totalIntervalCount > 0
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.minimumHeight: 240
                        spacing: Theme.sp2

                    // Left: Scene Video + Active Interval Overlay + Boundary Jump Bar
                    Rectangle {
                        Layout.fillWidth: true
                        Layout.preferredWidth: root.vm.showGpsMap ? 62 : 100
                        Layout.fillHeight: true
                        radius: Theme.rMd
                        color: Theme.stageBg
                        clip: true
                        border.width: 1
                        border.color: Theme.borderDefault

                        VideoFrameItem {
                            id: sceneVideo
                            anchors.fill: parent
                            Component.onCompleted: root.vm.attach_video_item(sceneVideo)
                        }

                        VideoLoadingOverlay {
                            active: root.vm.videoLoading
                            text: qsTr("Loading video…")
                        }

                        // Top-left active interval overlay pill
                        Rectangle {
                            visible: root.vm.hasSelectedInterval
                            anchors.left: parent.left
                            anchors.top: parent.top
                            anchors.margins: Theme.sp2 + 2
                            height: 28
                            radius: Theme.rSm
                            color: "#CC0B0F14"
                            border.width: 1
                            border.color: "#44FFFFFF"
                            implicitWidth: Math.min(parent.width - 24, ovRow.implicitWidth + 16)

                            Row {
                                id: ovRow
                                anchors.centerIn: parent
                                spacing: 6
                                Rectangle {
                                    width: 8; height: 8; radius: height / 2
                                    anchors.verticalCenter: parent.verticalCenter
                                    color: root.vm.selectedInterval.colorHex || "#5E9BB8"
                                }
                                Text {
                                    text: {
                                        const it = root.vm.selectedInterval
                                        return (it.indexLabel || "") + " · " + (it.conditionCode || it.conditionName || "") + " · " + (it.isGps ? qsTr("GPS Geofence") : qsTr("Manual")) + " · " + (it.rangeText || "")
                                    }
                                    color: "#F8FAFC"
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsCaption
                                    font.weight: Font.DemiBold
                                    font.features: { "tnum": 1 }
                                    elide: Text.ElideRight
                                }
                            }
                        }

                        // Bottom boundary jump & loop bar
                        Rectangle {
                            visible: root.vm.hasSelectedInterval
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.bottom: parent.bottom
                            height: 38
                            color: "#CC0B0F14"

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: Theme.sp3
                                anchors.rightMargin: Theme.sp3
                                spacing: 6

                                Text {
                                    text: qsTr("Boundary jump:")
                                    color: "#94A3B8"
                                    font.family: Theme.fontFamily
                                    font.pixelSize: 11
                                }

                                Repeater {
                                    model: [
                                        { key: "start", label: qsTr("Start F%1").arg(root.vm.draftStartFrame) },
                                        { key: "mid", label: qsTr("Mid F%1").arg(Math.floor((root.vm.draftStartFrame + root.vm.draftEndFrame) / 2)) },
                                        { key: "end", label: qsTr("End F%1").arg(root.vm.draftEndFrame) }
                                    ]
                                    delegate: Rectangle {
                                        required property var modelData
                                        readonly property bool act: root.vm.activeBoundary === modelData.key
                                        height: 24
                                        radius: Theme.rSm
                                        implicitWidth: jmpTxt.implicitWidth + 14
                                        color: act ? "#E7EBF1" : (jmpHover.hovered ? "#3DFFFFFF" : "#26FFFFFF")
                                        border.width: 1
                                        border.color: act ? "#E7EBF1" : "#44FFFFFF"
                                        Text {
                                            id: jmpTxt
                                            anchors.centerIn: parent
                                            text: modelData.label
                                            color: act ? "#111827" : "#FFFFFF"
                                            font.family: Theme.fontFamily
                                            font.pixelSize: 11
                                            font.weight: Font.DemiBold
                                            font.features: { "tnum": 1 }
                                        }
                                        HoverHandler { id: jmpHover }
                                        TapHandler { onTapped: root.vm.jumpToBoundary(modelData.key) }
                                    }
                                }

                                Item { Layout.fillWidth: true }

                                Rectangle {
                                    height: 24
                                    radius: height / 2
                                    implicitWidth: loopRow.implicitWidth + 14
                                    color: root.vm.loopInterval ? "#33E7EBF1" : "#22FFFFFF"
                                    border.width: 1
                                    border.color: root.vm.loopInterval ? "#E7EBF1" : "#44FFFFFF"
                                    Row {
                                        id: loopRow
                                        anchors.centerIn: parent
                                        spacing: 5
                                        Rectangle {
                                            width: 6; height: 6; radius: height / 2
                                            anchors.verticalCenter: parent.verticalCenter
                                            color: root.vm.loopInterval ? "#E7EBF1" : "#94A3B8"
                                        }
                                        Text {
                                            text: qsTr("Loop interval")
                                            color: "#E2E8F0"
                                            font.family: Theme.fontFamily
                                            font.pixelSize: 11
                                            font.weight: Font.Medium
                                        }
                                    }
                                    TapHandler { onTapped: root.vm.toggleLoopInterval() }
                                }
                            }
                        }
                    }

                    // Right: Synchronized Offline MBTiles GPS Context Viewport
                    Rectangle {
                        visible: root.vm.showGpsMap
                        Layout.fillWidth: true
                        Layout.preferredWidth: 38
                        Layout.fillHeight: true
                        radius: Theme.rMd
                        clip: true
                        border.width: 1
                        border.color: Theme.borderDefault

                        TrajectoryMapItem {
                            id: reviewMap
                            anchors.fill: parent
                            points: root.vm.trackPoints
                            pointColors: root.vm.trackPointColors
                            currentIndex: root.vm.trackIndex
                            satelliteMode: true
                            followPosition: false
                            showGeofences: true
                            basemapRoot: root.vm.basemapRoot
                            geofences: root.vm.geofences
                            activeTool: "pan"
                            selectedZoneId: root.vm.selectedInterval.sourceZoneId || root.vm.selectedZoneId
                            onTrackPointClicked: (idx) => root.vm.seekToTrackIndex(idx)
                            onZoneSelected: (zoneId) => root.vm.selectIntervalByZone(zoneId)
                        }

                        Rectangle {
                            anchors.left: parent.left
                            anchors.top: parent.top
                            anchors.margins: Theme.sp2
                            height: 26
                            radius: Theme.rSm
                            color: "#F2FFFFFF"
                            border.width: 1
                            border.color: Theme.borderDefault
                            implicitWidth: Math.min(parent.width - 16, gpsLblRow.implicitWidth + 14)

                            Row {
                                id: gpsLblRow
                                anchors.centerIn: parent
                                spacing: 5
                                Rectangle {
                                    width: 7; height: 7; radius: 3.5
                                    anchors.verticalCenter: parent.verticalCenter
                                    color: root.vm.selectedInterval.colorHex || "#5E9BB8"
                                }
                                Text {
                                    text: root.vm.selectedInterval.sourceZoneName
                                          ? qsTr("GPS Context · %1").arg(root.vm.selectedInterval.sourceZoneName)
                                          : qsTr("GPS Trajectory Context")
                                    elide: Text.ElideRight
                                    color: Theme.textPrimary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: 11
                                    font.weight: Font.DemiBold
                                }
                            }
                        }
                    }
                }

                Transport {
                    visible: root.vm.totalIntervalCount > 0
                    Layout.fillWidth: true
                    playing: root.vm.playing
                    enabled: root.vm.canPlay
                    position: root.vm.durationSeconds > 0 ? Math.min(1, Math.max(0, root.vm.currentTimeSeconds / root.vm.durationSeconds)) : 0
                    currentTimeText: root.formatClock(root.vm.currentTimeSeconds)
                    endTimeText: root.formatClock(root.vm.durationSeconds)
                    frameText: root.vm.totalFrames > 0 ? qsTr("Frame %1").arg(root.vm.currentFrame) : ""
                    speedIndex: root.vm.speedIndex
                    showInOut: root.vm.hasSelectedInterval && !root.vm.isFinalized
                    onPlayToggled: root.vm.togglePlayPause()
                    onStepRequested: (d) => root.vm.stepFrames(d)
                    onSeekRequested: (pos) => root.vm.seekSeconds(pos * root.vm.durationSeconds)
                    onSpeedChanged: (i) => root.vm.setPlaybackRate([0.5, 1.0, 2.0][i] || 1.0)
                    onMarkInRequested: root.vm.captureStartFromCurrent()
                    onMarkOutRequested: root.vm.captureEndFromCurrent()
                }

                Timeline {
                    visible: root.vm.totalIntervalCount > 0
                    Layout.fillWidth: true
                    nameWidth: 84
                    laneHeight: 16
                    laneSet: root.vm.timelineLaneSet
                    duration: root.vm.durationSeconds
                    position: root.vm.currentTimeSeconds
                    defaultSpan: 15
                    onSeekRequested: (sec) => root.vm.seekSeconds(sec)
                }
            }
        }

        // Top: the interval queue (filling the room) and the selected interval with its
        // factor and level. Bottom (inspectorControls): frames, nudges and review actions.
        inspector: [
            // Section 1: Interval Review Queue
            Column {
                id: intervalQueue
                width: parent ? parent.width : 324
                spacing: Theme.sp2

                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("Intervals")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                    Text {
                        text: qsTr("↑↓ · Enter")
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: 11
                    }
                    Badge { text: String(root.vm.reviewIntervals.length); tone: "neutral" }
                }

                Rectangle {
                    visible: root.vm.totalIntervalCount === 0
                    width: parent.width
                    implicitHeight: emptyQueueCol.implicitHeight + 18
                    radius: Theme.rMd
                    color: Theme.bgSubtle
                    border.width: 1
                    border.color: Theme.borderDefault

                    Column {
                        id: emptyQueueCol
                        anchors.fill: parent
                        anchors.margins: 9
                        spacing: 6
                        RowLayout {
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
                                text: qsTr("No epochs computed yet for this recording. Run Compute Epochs in GPS Epoch or label intervals in Frame Epoch first.")
                                color: Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: 11
                            }
                        }
                        Button {
                            text: qsTr("Go to GPS Epoch")
                            variant: "secondary"
                            size: "sm"
                            onClicked: root.vm.openGpsEpoch()
                        }
                    }
                }

                Rectangle {
                    visible: root.vm.totalIntervalCount > 0 && root.vm.reviewIntervals.length === 0
                    width: parent.width
                    height: 54
                    radius: Theme.rMd
                    color: Theme.bgSubtle
                    border.width: 1
                    border.color: Theme.borderDefault
                    Text {
                        anchors.fill: parent
                        anchors.margins: 8
                        verticalAlignment: Text.AlignVCenter
                        wrapMode: Text.WordWrap
                        text: qsTr("No epoch intervals match the current filter.")
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }

                // The list fills the room above the selected interval and the controls.
                Flickable {
                    id: intervalList
                    objectName: "intervalList"
                    // The rest of the queue's height, measured after layout: reading the
                    // queue's implicitHeight inside the height binding was a binding loop.
                    property real otherHeight: 0
                    function measureOtherHeight() {
                        otherHeight = Math.max(0, intervalQueue.implicitHeight - height)
                    }
                    Connections {
                        target: intervalQueue
                        function onImplicitHeightChanged() { Qt.callLater(intervalList.measureOtherHeight) }
                    }
                    Component.onCompleted: measureOtherHeight()
                    readonly property real freeHeight: wb.inspectorTopRoom
                        - otherHeight
                        - (verifyPanel.visible ? verifyPanel.height + 1 + 2 * Theme.sp4 : 0)
                    visible: root.vm.reviewIntervals.length > 0
                    width: parent.width
                    height: Math.max(Math.min(intervalListCol.implicitHeight, 150), freeHeight)
                    contentWidth: width
                    contentHeight: intervalListCol.implicitHeight
                    clip: true
                    boundsBehavior: Flickable.StopAtBounds

                    KeyedColumn {
                        id: intervalListCol
                        width: parent.width
                        rowSpacing: 5
                        rows: root.vm.reviewIntervals
                        // Another filter shows another list: it applies at once. Confirming an
                        // interval under the unreviewed filter removes just that row, which closes up.
                        resetToken: root.vm.reviewFilter
                        delegate: Rectangle {
                            required property var modelData
                            readonly property bool sel: String(modelData.id || "") === root.vm.selectedIntervalId
                            width: intervalListCol.width
                            height: 46
                            radius: Theme.rMd
                            color: sel ? Theme.primarySubtle : (rowHover.hovered ? Theme.bgSubtle : Theme.bgSurface)
                            border.width: 1
                            border.color: sel ? Theme.primaryBorder : Theme.borderDefault

                            HoverHandler { id: rowHover }
                            TapHandler { onTapped: root.vm.selectInterval(modelData.id) }

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: Theme.sp2
                                anchors.rightMargin: Theme.sp2
                                spacing: 6

                                Rectangle { width: 8; height: 8; radius: height / 2; color: modelData.colorHex || "#5E9BB8" }
                                Column {
                                    Layout.fillWidth: true
                                    spacing: 1
                                    RowLayout {
                                        width: parent.width
                                        spacing: 4
                                        Text {
                                            text: (modelData.indexLabel || "") + " · " + (modelData.conditionCode || modelData.conditionName || "")
                                            elide: Text.ElideRight
                                            color: sel ? Theme.primary : Theme.textPrimary
                                            font.family: Theme.fontFamily
                                            font.pixelSize: Theme.fsLabel
                                            font.weight: Font.DemiBold
                                        }
                                        Badge { text: modelData.origin || "Manual"; tone: modelData.originTone || "neutral" }
                                    }
                                    Text {
                                        text: modelData.rangeText || ""
                                        color: Theme.textSecondary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: 11
                                        font.features: { "tnum": 1 }
                                    }
                                }
                                Badge { text: modelData.stateLabel || "Pending"; tone: modelData.stateTone || "neutral" }
                            }
                        }
                    }
                }
            },

            Rectangle {
                width: parent ? parent.width : 324
                height: 1
                color: Theme.borderDefault
                visible: root.vm.hasSelectedInterval
            },

            // Section 2: Selected Interval Verification & Quick Correction
            Column {
                id: verifyPanel
                width: parent ? parent.width : 324
                visible: root.vm.hasSelectedInterval
                spacing: Theme.sp2 + 2

                RowLayout {
                    width: parent.width
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("Verify %1 · %2").arg(root.vm.selectedInterval.indexLabel || "").arg(root.vm.selectedInterval.conditionCode || root.vm.selectedInterval.conditionName || "")
                        elide: Text.ElideRight
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                    Badge {
                        text: root.vm.selectedInterval.stateLabel || qsTr("Pending")
                        tone: root.vm.selectedInterval.stateTone || "neutral"
                    }
                }

                // Provenance card
                Card {
                    width: parent.width
                    Column {
                        width: parent.width
                        spacing: 4
                        RowLayout {
                            width: parent.width
                            Text { text: qsTr("Origin"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 11 }
                            Text {
                                Layout.fillWidth: true
                                horizontalAlignment: Text.AlignRight
                                text: root.vm.selectedInterval.isGps
                                      ? qsTr("GPS Geofence · %1").arg(root.vm.selectedInterval.sourceZoneName || "")
                                      : qsTr("Manual frame label")
                                elide: Text.ElideRight
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                            }
                        }
                        RowLayout {
                            width: parent.width
                            Text { text: qsTr("Boundary state"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 11 }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 4
                                Item { Layout.fillWidth: true }
                                Icon {
                                    visible: root.vm.selectedInterval.overlapTrimmed === true
                                    name: "alert"
                                    size: 12
                                    color: Theme.warning
                                }
                                Text {
                                    text: root.vm.selectedInterval.overlapTrimmed
                                          ? qsTr("Overlap trimmed (flagged)")
                                          : (root.vm.draftDirty ? qsTr("Modified (unsaved)") : qsTr("Matched cleanly"))
                                    color: root.vm.selectedInterval.overlapTrimmed ? Theme.textPrimary : (root.vm.draftDirty ? Theme.primary : Theme.textSecondary)
                                    font.family: Theme.fontFamily
                                    font.pixelSize: 11
                                }
                            }
                        }
                    }
                }

                // Factor & Level correction
                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: 3
                        Text { text: qsTr("Factor"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        Select {
                            id: factorSelect
                            width: parent.width
                            enabled: !root.vm.isFinalized
                            model: root.vm.factorOptions
                            currentIndex: root.optionIndexForValue(root.vm.factorOptions, root.vm.draftFactorId)
                            manageable: true
                            busy: root.vm.designBusy
                            menuMinWidth: 230
                            addLabel: qsTr("Add factor")
                            addPlaceholder: qsTr("Factor name, e.g. Road type")
                            removeTooltip: qsTr("Remove factor")
                            onAddRequested: (name) => root.vm.addFactor(name, "review")
                            onRemoveRequested: (idx) => {
                                designRemovalDialog.setOrigin(factorSelect)
                                root.vm.removeFactor(root.vm.factorOptions[idx].value)
                            }
                            onActivated: (idx) => {
                                const opts = root.vm.factorOptions
                                if (idx >= 0 && idx < opts.length)
                                    root.vm.setDraftFactor(opts[idx].value)
                            }
                        }
                    }
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: 3
                        Text { text: qsTr("Level"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        Select {
                            id: levelSelect
                            width: parent.width
                            enabled: !root.vm.isFinalized && root.vm.draftFactorId !== ""
                            model: root.vm.draftLevelOptions
                            currentIndex: root.optionIndexForValue(root.vm.draftLevelOptions, root.vm.draftLevelId)
                            manageable: true
                            busy: root.vm.designBusy
                            menuAlign: "right"
                            menuMinWidth: 230
                            addLabel: qsTr("Add level")
                            addPlaceholder: qsTr("Level name, e.g. Highway")
                            removeTooltip: qsTr("Remove level")
                            onAddRequested: (name) => root.vm.addLevel(root.vm.draftFactorId, name, "review")
                            onRemoveRequested: (idx) => {
                                designRemovalDialog.setOrigin(levelSelect)
                                root.vm.removeLevel(root.vm.draftFactorId, root.vm.draftLevelOptions[idx].value)
                            }
                            onActivated: (idx) => {
                                const opts = root.vm.draftLevelOptions
                                if (idx >= 0 && idx < opts.length)
                                    root.vm.setDraftLevel(opts[idx].value)
                            }
                        }
                    }
                }

            }
        ]

        inspectorControls: [
            Column {
                id: verifyControls
                width: parent ? parent.width : 324
                visible: root.vm.hasSelectedInterval
                spacing: wb.controlSpacing

                // Frame range steppers; the ±5 frame nudges sit on the label rows
                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: wb.controlLabelGap
                        // Label with the ±5 frame nudges on its right.
                        RowLayout {
                            width: parent.width
                            spacing: 2
                            Text { Layout.fillWidth: true; text: qsTr("START FRAME"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 10; font.weight: Font.DemiBold }
                            Repeater {
                                model: [-5, 5]
                                delegate: Rectangle {
                                    required property int modelData
                                    width: nudgeText.implicitWidth + 8
                                    height: 16
                                    radius: Theme.rXs
                                    opacity: root.vm.isFinalized ? 0.45 : 1.0
                                    color: nudgeHover.hovered && !root.vm.isFinalized ? Theme.bgHover : Theme.bgSurface
                                    border.width: 1
                                    border.color: Theme.borderDefault
                                    Text {
                                        id: nudgeText
                                        anchors.centerIn: parent
                                        text: (modelData > 0 ? "+" : "−") + Math.abs(modelData) + "f"
                                        color: Theme.textSecondary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: 10
                                        font.weight: Font.DemiBold
                                        font.features: { "tnum": 1 }
                                    }
                                    HoverHandler { id: nudgeHover }
                                    TapHandler {
                                        enabled: !root.vm.isFinalized
                                        onTapped: root.vm.nudgeDraftStart(modelData)
                                    }
                                }
                            }
                        }
                        FrameField {
                            width: parent.width
                            size: "sm"
                            enabled: !root.vm.isFinalized
                            from: 0
                            to: Math.max(0, root.vm.totalFrames - 1)
                            currentFrame: root.vm.totalFrames > 0 ? root.vm.currentFrame : -1
                            value: root.vm.draftStartFrame
                            onValueModified: (v) => root.vm.setDraftStartFrame(v)
                        }
                    }
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: wb.controlLabelGap
                        // Label with the ±5 frame nudges on its right.
                        RowLayout {
                            width: parent.width
                            spacing: 2
                            Text { Layout.fillWidth: true; text: qsTr("END FRAME"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 10; font.weight: Font.DemiBold }
                            Repeater {
                                model: [-5, 5]
                                delegate: Rectangle {
                                    required property int modelData
                                    width: nudgeText.implicitWidth + 8
                                    height: 16
                                    radius: Theme.rXs
                                    opacity: root.vm.isFinalized ? 0.45 : 1.0
                                    color: nudgeHover.hovered && !root.vm.isFinalized ? Theme.bgHover : Theme.bgSurface
                                    border.width: 1
                                    border.color: Theme.borderDefault
                                    Text {
                                        id: nudgeText
                                        anchors.centerIn: parent
                                        text: (modelData > 0 ? "+" : "−") + Math.abs(modelData) + "f"
                                        color: Theme.textSecondary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: 10
                                        font.weight: Font.DemiBold
                                        font.features: { "tnum": 1 }
                                    }
                                    HoverHandler { id: nudgeHover }
                                    TapHandler {
                                        enabled: !root.vm.isFinalized
                                        onTapped: root.vm.nudgeDraftEnd(modelData)
                                    }
                                }
                            }
                        }
                        FrameField {
                            width: parent.width
                            size: "sm"
                            enabled: !root.vm.isFinalized
                            from: 0
                            to: Math.max(0, root.vm.totalFrames - 1)
                            currentFrame: root.vm.totalFrames > 0 ? root.vm.currentFrame : -1
                            value: root.vm.draftEndFrame
                            onValueModified: (v) => root.vm.setDraftEndFrame(v)
                        }
                    }
                }

                // Primary review actions
                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Button {
                        Layout.fillWidth: true; Layout.preferredWidth: 1
                        size: "sm"
                        text: qsTr("Confirm & Next")
                        // One primary per screen: Confirm & Next leads until the review can be
                        // published, then "Confirm & Publish Epoch Review" takes over.
                        variant: root.reviewReadyToPublish || root.vm.isFinalized ? "secondary" : "primary"
                        enabled: root.vm.hasSelectedInterval
                        blocked: root.vm.isFinalized
                        onClicked: root.vm.confirmAndNext()
                    }
                    Button {
                        Layout.fillWidth: true; Layout.preferredWidth: 1
                        text: qsTr("Delete")
                        size: "sm"
                        variant: "danger-outline"
                        enabled: root.vm.hasSelectedInterval
                        blocked: root.vm.isFinalized
                        onClicked: root.vm.deleteSelectedInterval()
                    }
                }

                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Button {
                        Layout.fillWidth: true; Layout.preferredWidth: 1
                        text: qsTr("Save Edit")
                        variant: "secondary"
                        size: "sm"
                        enabled: root.vm.draftDirty || root.vm.isFinalized
                        blocked: root.vm.isFinalized
                        onClicked: root.vm.saveIntervalEdit()
                    }
                    Button {
                        Layout.fillWidth: true; Layout.preferredWidth: 1
                        text: qsTr("Restore GPS Auto")
                        variant: "secondary"
                        size: "sm"
                        enabled: !!root.vm.selectedInterval.canRestoreGps
                        blocked: root.vm.isFinalized && !!root.vm.selectedInterval.canRestoreGps
                        onClicked: root.vm.restoreSelectedGpsAuto()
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
                spacing: 6

                ProgressBar { width: parent.width; value: root.vm.reviewProgress }

                Text {
                    width: parent.width
                    text: root.vm.isFinalized
                          ? qsTr("Published · All %1 interval(s) locked for Statistics & Export").arg(root.vm.totalIntervalCount)
                          : qsTr("%1 / %2 confirmed · Unedited keep auto result").arg(root.vm.confirmedIntervalCount).arg(root.vm.totalIntervalCount)
                    elide: Text.ElideRight
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: 11
                }

                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Button {
                        id: publishButton
                        Layout.fillWidth: true
                        text: root.vm.isFinalized ? qsTr("Reopen Review") : qsTr("Confirm & Publish Epoch Review")
                        variant: root.reviewReadyToPublish ? "primary" : "secondary"
                        enabled: root.vm.isFinalized || root.vm.canPublishReview
                        blocked: root.vm.publishBlocked
                        onClicked: {
                            if (root.vm.isFinalized)
                                root.vm.reopenSections()
                            else
                                root.vm.publishReview()
                        }
                    }
                    Button {
                        visible: root.vm.isFinalized
                        text: qsTr("Export")
                        variant: "secondary"
                        onClicked: root.vm.exportSections()
                    }
                }
            }
        }
    }

    // Onboarding tour anchors (viewmodels/guide/epoch_review.py).
    GuideTarget { key: "epochReview.filters"; target: filterBar }
    GuideTarget { key: "epochReview.intervals"; target: intervalQueue }
    GuideTarget { key: "epochReview.stage"; target: reviewStage }
    GuideTarget { key: "epochReview.verify"; target: verifyPanel }
    GuideTarget { key: "epochReview.publish"; target: publishButton }

    // Workflow guard hints: frames what has to be done first (vm.guardKey).
    GuardHint {
        vm: root.vm
        target: ({ "finalized": publishButton, "no_intervals": emptyStage })[root.vm.guardKey] || null
        placement: root.vm.guardKey === "no_intervals" ? "auto" : "left"
    }

    // A factor or level that saved work uses: list what its removal releases.
    DesignRemovalDialog {
        id: designRemovalDialog
        prompt: root.vm.removalPrompt
        onConfirmed: root.vm.confirmDesignRemoval()
        onCancelled: root.vm.cancelDesignRemoval()
    }
}

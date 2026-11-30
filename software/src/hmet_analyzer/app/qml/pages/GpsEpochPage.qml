import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components
import "templates" as Templates
import "epoch"

// Workbench page 9 (GPS Epoch): interactive offline/hybrid map + CAD geofence
// drawing + factor/level automation + Picture-in-Picture scene video + manual frame backup.
Item {
    id: root

    required property var vm
    property int activeTab: 1
    property bool newFactorOpen: false
    property bool newLevelOpen: false
    property bool pasteCoordsOpen: false
    property string newFactorText: ""
    property string newLevelText: ""
    // In-page guard action: "Open Experiment design" (GpsEpochViewModel._guard_action).
    Connections {
        target: root.vm
        function onGuardLocalAction(name) {
            if (name === "design-tab")
                root.activeTab = 3
        }
    }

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

    function commitCoordNumber(raw, fallback) {
        const v = Number(String(raw || "").trim())
        return Number.isFinite(v) ? v : fallback
    }

    Shortcut {
        sequence: "Space"
        enabled: root.vm.pageVisible && root.activeTab === 1
        onActivated: root.vm.togglePlayPause()
    }
    Shortcut {
        sequence: "Left"
        enabled: root.vm.pageVisible && root.activeTab === 1
        onActivated: root.vm.stepFrames(-1)
    }
    Shortcut {
        sequence: "Right"
        enabled: root.vm.pageVisible && root.activeTab === 1
        onActivated: root.vm.stepFrames(1)
    }
    Shortcut {
        sequence: "Escape"
        enabled: root.vm.pageVisible && root.activeTab === 1 && mapItem.drawingVertexCount > 0
        onActivated: mapItem.clearDraft()
    }
    Shortcut {
        sequence: "Return"
        enabled: root.vm.pageVisible && root.activeTab === 1 && root.vm.activeTool === "polygon" && mapItem.drawingVertexCount >= 3
        onActivated: mapItem.finishPolygon()
    }

    Templates.WorkbenchPage {
        id: wb
        anchors.fill: parent
        title: qsTr("GPS Epoch")
        subtitle: qsTr("Draw GPS geofences, bind factors & levels, and auto-compute epoch intervals")
        showRecords: root.activeTab === 1
        inspectorWidth: root.activeTab === 1 ? 348 : 0

        headerTabs: Tabs {
            id: gpsTabs
            model: [
                { text: qsTr("Labels") },
                { text: qsTr("GPS Epoch") },
                { text: qsTr("Review") },
                { text: qsTr("Experiment design") }
            ]
            currentIndex: root.activeTab
            onActivated: (idx) => {
                if (idx === 0) {
                    root.vm.backToEpochLabels()
                    currentIndex = root.activeTab
                    return
                }
                if (idx === 2) {
                    root.vm.openEpochReview()
                    currentIndex = root.activeTab
                    return
                }
                root.activeTab = idx
            }
        }

        headerActions: [
            Row {
                anchors.verticalCenter: parent ? parent.verticalCenter : undefined
                spacing: Theme.sp3
                visible: root.activeTab === 1

                Column {
                    spacing: 1
                    Text {
                        text: qsTr("ZONES")
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: 10
                        font.weight: Font.DemiBold
                    }
                    Text {
                        text: String(root.vm.geofences.length)
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        font.weight: Font.DemiBold
                        font.features: { "tnum": 1 }
                    }
                }
                Column {
                    spacing: 1
                    Text {
                        text: qsTr("AUTO EPOCHS")
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: 10
                        font.weight: Font.DemiBold
                    }
                    Text {
                        text: String(root.vm.previewCandidateCount)
                        color: Theme.primary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        font.weight: Font.DemiBold
                        font.features: { "tnum": 1 }
                    }
                }
                Column {
                    spacing: 1
                    Text {
                        text: qsTr("SPEED")
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: 10
                        font.weight: Font.DemiBold
                    }
                    Text {
                        text: root.vm.speedText
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        font.weight: Font.DemiBold
                        font.features: { "tnum": 1 }
                    }
                }
                Column {
                    spacing: 1
                    Text {
                        text: qsTr("HEADING")
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: 10
                        font.weight: Font.DemiBold
                    }
                    Text {
                        text: root.vm.headingText
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        font.weight: Font.DemiBold
                        font.features: { "tnum": 1 }
                    }
                }
            },
            Button {
                id: finalizeButton
                visible: root.activeTab === 1
                text: root.vm.isFinalized ? qsTr("Reopen") : qsTr("Mark recording complete")
                variant: "secondary"
                size: "sm"
                enabled: root.vm.isFinalized || root.vm.canFinalize
                blocked: root.vm.finalizeBlocked
                onClicked: {
                    if (root.vm.isFinalized)
                        root.vm.reopenSections()
                    else
                        root.vm.finalizeSections()
                }
            },
            Button {
                text: qsTr("Manage versions…")
                icon: "folder"
                variant: "ghost"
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

        stage: Item {
            anchors.fill: parent

            ColumnLayout {
                anchors.fill: parent
                visible: root.activeTab === 1
                spacing: Theme.sp2

                // CAD Geofence Drawing & Map Toolbar directly above map + PiP
                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp2

                    Segmented {
                        size: "sm"
                        model: [qsTr("Road"), qsTr("Satellite")]
                        currentIndex: root.vm.satelliteMode ? 1 : 0
                        onActivated: (idx) => root.vm.setMapStyleIndex(idx)
                    }

                    // Drawing Toolstrip pill bar
                    Rectangle {
                        id: toolStrip
                        height: 30
                        radius: Theme.rSm
                        color: Theme.bgSurface
                        border.width: 1
                        border.color: Theme.borderDefault
                        implicitWidth: toolRow.implicitWidth + 8

                        Row {
                            id: toolRow
                            anchors.centerIn: parent
                            spacing: 2

                            Repeater {
                                model: [
                                    { id: "pan", label: qsTr("Pan") },
                                    { id: "circle", label: qsTr("Circle") },
                                    { id: "polygon", label: qsTr("Polygon") },
                                    { id: "edit", label: qsTr("Edit pts") }
                                ]
                                delegate: Rectangle {
                                    required property var modelData
                                    readonly property bool drawLocked: (modelData.id === "circle" || modelData.id === "polygon") && !root.vm.hasValidDesign
                                    readonly property bool active: root.vm.activeTool === modelData.id
                                    height: 24
                                    radius: 4
                                    implicitWidth: toolTxt.implicitWidth + 14
                                    opacity: drawLocked ? 0.42 : 1.0
                                    color: active ? Theme.primarySubtle : (!drawLocked && toolHover.hovered ? Theme.bgSubtle : "transparent")
                                    border.width: 1
                                    border.color: active ? Theme.primaryBorder : "transparent"

                                    Text {
                                        id: toolTxt
                                        anchors.centerIn: parent
                                        text: modelData.label
                                        color: active ? Theme.primary : (drawLocked ? Theme.textMuted : Theme.textSecondary)
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsCaption
                                        font.weight: active ? Font.DemiBold : Font.Medium
                                    }

                                    HoverHandler { id: toolHover; enabled: !drawLocked }
                                    TapHandler {
                                        onTapped: root.vm.setActiveTool(modelData.id)
                                    }
                                }
                            }
                        }
                    }

                    // Finish polygon pill when >= 3 vertices have been clicked
                    Button {
                        visible: root.vm.activeTool === "polygon" && mapItem.drawingVertexCount >= 3
                        text: qsTr("Finish (%1)").arg(mapItem.drawingVertexCount)
                        variant: "secondary"
                        size: "sm"
                        onClicked: mapItem.finishPolygon()
                    }

                    // Undo / Delete mini group
                    Rectangle {
                        height: 30
                        radius: Theme.rSm
                        color: Theme.bgSurface
                        border.width: 1
                        border.color: Theme.borderDefault
                        implicitWidth: actionMiniRow.implicitWidth + 8

                        Row {
                            id: actionMiniRow
                            anchors.centerIn: parent
                            spacing: 2

                            Rectangle {
                                height: 24
                                radius: 4
                                implicitWidth: undoTxt.implicitWidth + 12
                                color: undoHover.hovered ? Theme.bgSubtle : "transparent"
                                Text {
                                    id: undoTxt
                                    anchors.centerIn: parent
                                    text: qsTr("Undo")
                                    color: Theme.textSecondary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsCaption
                                }
                                HoverHandler { id: undoHover }
                                TapHandler {
                                    onTapped: {
                                        if (mapItem.drawingVertexCount > 0)
                                            mapItem.undoDraftVertex()
                                        else
                                            root.vm.undoLastGeofenceEdit()
                                    }
                                }
                            }

                            Rectangle {
                                height: 24
                                radius: 4
                                implicitWidth: delTxt.implicitWidth + 12
                                color: delHover.hovered ? Theme.bgSubtle : "transparent"
                                Text {
                                    id: delTxt
                                    anchors.centerIn: parent
                                    text: mapItem.drawingVertexCount > 0 ? qsTr("Cancel") : qsTr("Del")
                                    color: mapItem.drawingVertexCount > 0 || root.vm.selectedZoneId !== "" ? Theme.danger : Theme.textMuted
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsCaption
                                }
                                HoverHandler { id: delHover }
                                TapHandler {
                                    onTapped: {
                                        if (mapItem.drawingVertexCount > 0)
                                            mapItem.clearDraft()
                                        else
                                            root.vm.deleteSelectedZone()
                                    }
                                }
                            }
                        }
                    }

                    Item { Layout.fillWidth: true }

                    Chip {
                        text: qsTr("Follow")
                        icon: "target"
                        checked: root.vm.followPosition
                        onToggled: root.vm.toggleFollowPosition()
                    }
                    Chip {
                        text: qsTr("Geofences")
                        icon: "flag"
                        checked: root.vm.showGeofences
                        onToggled: root.vm.toggleGeofences()
                    }
                    Chip {
                        id: pipChip
                        text: qsTr("PiP")
                        checked: root.vm.pipVisible
                        onToggled: root.vm.togglePip()
                    }
                }

                // Interactive Geofence Map Stage + PiP Scene Video + HUD
                Rectangle {
                    id: mapFrame
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumHeight: 240
                    radius: Theme.rMd
                    clip: true
                    border.width: 1
                    border.color: Theme.borderDefault

                    TrajectoryMapItem {
                        id: mapItem
                        anchors.fill: parent
                        points: root.vm.trackPoints
                        pointColors: root.vm.trackPointColors
                        currentIndex: root.vm.trackIndex
                        satelliteMode: root.vm.satelliteMode
                        followPosition: root.vm.followPosition
                        showGeofences: root.vm.showGeofences
                        basemapRoot: root.vm.basemapRoot
                        geofences: root.vm.geofences
                        activeTool: root.vm.activeTool
                        selectedZoneId: root.vm.selectedZoneId
                        selectedVertexIndex: root.vm.selectedVertexIndex
                        onCircleDrawn: (lat, lon, radiusM) => root.vm.addCircleGeofence(lat, lon, radiusM)
                        onPolygonCompleted: (verts) => root.vm.addPolygonGeofence(verts)
                        onVertexMoved: (zoneId, vIdx, lat, lon) => root.vm.moveMapHandle(zoneId, vIdx, lat, lon)
                        onCircleResized: (zoneId, radiusM) => root.vm.resizeCircleHandle(zoneId, radiusM)
                        onZoneSelected: (zoneId) => root.vm.selectZone(zoneId)
                        onVertexSelected: (zoneId, vIdx) => root.vm.selectVertex(zoneId, vIdx)
                        onTrackPointClicked: (idx) => root.vm.seekToTrackIndex(idx)
                    }

                    // Top-left active drawing hint pill
                    Rectangle {
                        anchors.left: parent.left
                        anchors.top: parent.top
                        anchors.margins: Theme.sp3
                        height: 28
                        radius: Theme.rSm
                        color: "#F8FFFFFF"
                        border.width: 1
                        border.color: Theme.borderDefault
                        implicitWidth: Math.min(parent.width - (root.vm.pipVisible ? 260 : 32), hintRow.implicitWidth + 18)

                        Row {
                            id: hintRow
                            anchors.centerIn: parent
                            spacing: 6
                            Rectangle {
                                width: 8; height: 8; radius: 4
                                anchors.verticalCenter: parent.verticalCenter
                                color: !root.vm.hasValidDesign ? "#DC2626"
                                     : (root.vm.activeTool === "circle" ? "#2F7A99"
                                     : (root.vm.activeTool === "polygon" ? "#5E9BB8"
                                     : (root.vm.activeTool === "edit" ? "#3E8E85" : Theme.textMuted)))
                            }
                            Text {
                                text: {
                                    if (!root.vm.hasValidDesign)
                                        return qsTr("Define a Factor & Level first (right panel or Labels) to unlock geofence drawing")
                                    if (root.vm.activeTool === "circle")
                                        return qsTr("Circle · Drag from center to set radius · Binds to %1").arg(root.vm.activeTargetLabel || root.vm.activeTargetCode)
                                    if (root.vm.activeTool === "polygon")
                                        return mapItem.drawingVertexCount > 0
                                            ? qsTr("Polygon (%1 pts) · Closing binds to %2").arg(mapItem.drawingVertexCount).arg(root.vm.activeTargetLabel || root.vm.activeTargetCode)
                                            : qsTr("Polygon · Click vertices around zone · Binds to %1").arg(root.vm.activeTargetLabel || root.vm.activeTargetCode)
                                    if (root.vm.activeTool === "edit")
                                        return qsTr("Edit pts · Drag P1–Pn vertices or circle handles, click track to seek")
                                    return qsTr("Pan · Scroll to zoom, drag to pan, click geofence or track")
                                }
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                                font.weight: Font.Medium
                                elide: Text.ElideRight
                            }
                        }
                    }

                    // Picture-in-picture scene video (top-right)
                    Rectangle {
                        visible: root.vm.pipVisible
                        anchors.top: parent.top
                        anchors.right: parent.right
                        anchors.margins: Theme.sp3
                        width: 224
                        height: 132
                        radius: Theme.rMd
                        color: Theme.stageBg
                        clip: true
                        border.width: 2
                        border.color: Theme.bgSurface

                        VideoFrameItem {
                            id: pipFrame
                            anchors.fill: parent
                            Component.onCompleted: root.vm.attach_video_item(pipFrame)
                        }

                        Rectangle {
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.bottom: parent.bottom
                            height: 22
                            color: "#AA0B0F14"
                            Text {
                                anchors.left: parent.left
                                anchors.leftMargin: 8
                                anchors.verticalCenter: parent.verticalCenter
                                text: qsTr("Scene PiP · Frame %1").arg(root.vm.currentFrame)
                                color: "#E2E8F0"
                                font.family: Theme.fontFamily
                                font.pixelSize: 11
                                font.features: { "tnum": 1 }
                            }
                        }
                    }

                    // Bottom-left Telemetry + Cursor GPS HUD
                    Row {
                        anchors.left: parent.left
                        anchors.bottom: parent.bottom
                        anchors.margins: Theme.sp3
                        spacing: Theme.sp2

                        Rectangle {
                            width: 88; height: 46; radius: Theme.rMd; color: "#F8FFFFFF"; border.width: 1; border.color: Theme.borderDefault
                            Column {
                                anchors.centerIn: parent
                                Text { text: qsTr("SPEED"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold; font.capitalization: Theme.groupCapitalization }
                                Text { text: root.vm.speedText; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Theme.weightSemibold; font.features: { "tnum": 1 } }
                            }
                        }
                        Rectangle {
                            width: 158; height: 46; radius: Theme.rMd; color: "#F8FFFFFF"; border.width: 1; border.color: Theme.borderDefault
                            Column {
                                anchors.centerIn: parent
                                Text { text: qsTr("VEHICLE GPS"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold; font.capitalization: Theme.groupCapitalization }
                                Text { text: root.vm.coordText; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Theme.weightSemibold; font.features: { "tnum": 1 } }
                            }
                        }
                        Rectangle {
                            width: 176; height: 46; radius: Theme.rMd; color: "#F8FFFFFF"; border.width: 1; border.color: Theme.borderDefault
                            Column {
                                anchors.centerIn: parent
                                Text { text: qsTr("CURSOR · %1").arg(mapItem.zoomText); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold; font.capitalization: Theme.groupCapitalization }
                                Text { text: mapItem.cursorCoordText; color: Theme.primary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Theme.weightSemibold; font.features: { "tnum": 1 } }
                            }
                        }
                    }

                    // Bottom-right Zoom & Fit controls
                    Rectangle {
                        anchors.right: parent.right
                        anchors.bottom: parent.bottom
                        anchors.margins: Theme.sp3
                        width: 34
                        height: 98
                        radius: Theme.rMd
                        color: "#F8FFFFFF"
                        border.width: 1
                        border.color: Theme.borderDefault

                        Column {
                            anchors.fill: parent
                            Item {
                                width: 34; height: 32
                                Text { anchors.centerIn: parent; text: "+"; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 16; font.weight: Font.DemiBold }
                                TapHandler { onTapped: mapItem.zoomIn() }
                            }
                            Rectangle { width: 22; height: 1; anchors.horizontalCenter: parent.horizontalCenter; color: Theme.borderDefault }
                            Item {
                                width: 34; height: 32
                                Text { anchors.centerIn: parent; text: "−"; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 16; font.weight: Font.DemiBold }
                                TapHandler { onTapped: mapItem.zoomOut() }
                            }
                            Rectangle { width: 22; height: 1; anchors.horizontalCenter: parent.horizontalCenter; color: Theme.borderDefault }
                            Item {
                                width: 34; height: 32
                                Text { anchors.centerIn: parent; text: qsTr("Fit"); color: Theme.primary; font.family: Theme.fontFamily; font.pixelSize: 11; font.weight: Font.DemiBold }
                                TapHandler { onTapped: mapItem.fitTrack() }
                            }
                        }
                    }
                }

                Transport {
                    Layout.fillWidth: true
                    playing: root.vm.playing
                    enabled: root.vm.canPlay
                    position: root.vm.durationSeconds > 0 ? Math.min(1, Math.max(0, root.vm.currentTimeSeconds / root.vm.durationSeconds)) : 0
                    currentTimeText: root.formatClock(root.vm.currentTimeSeconds)
                    endTimeText: root.formatClock(root.vm.durationSeconds)
                    frameText: root.vm.totalFrames > 0 ? qsTr("Frame %1").arg(root.vm.currentFrame) : ""
                    speedIndex: root.vm.speedIndex
                    showInOut: root.vm.inspectorTab === 1
                    onPlayToggled: root.vm.togglePlayPause()
                    onStepRequested: (d) => root.vm.stepFrames(d)
                    onSeekRequested: (pos) => root.vm.seekSeconds(pos * root.vm.durationSeconds)
                    onSpeedChanged: (i) => root.vm.setPlaybackRate([0.5, 1.0, 2.0][i] || 1.0)
                    onMarkInRequested: root.vm.setInFrame()
                    onMarkOutRequested: root.vm.setOutFrame()
                }

                Timeline {
                    Layout.fillWidth: true
                    nameWidth: 84
                    lanes: root.vm.timelineLanes
                    duration: root.vm.durationSeconds
                    position: root.vm.currentTimeSeconds
                    defaultSpan: 15
                    onSeekRequested: (sec) => root.vm.seekSeconds(sec)
                }
            }

            EpochDesignTab {
                anchors.fill: parent
                visible: root.activeTab === 3
                vm: root.vm
            }
        }

        inspector: [
            // Inspector Mode Switcher: Geofences vs Manual frame backup
            Segmented {
                id: inspectorModeSwitch
                width: parent ? parent.width : 316
                model: [qsTr("Geofences (%1)").arg(root.vm.geofences.length), qsTr("Manual frame")]
                currentIndex: root.vm.inspectorTab
                onActivated: (idx) => root.vm.setInspectorTab(idx)
            },

            // ==================== TAB 0: GEOFENCES ====================
            Column {
                id: geofenceColumn
                width: parent ? parent.width : 316
                visible: root.vm.inspectorTab === 0
                spacing: Theme.sp3

                // 0a. Locked gate until at least one Factor & Level exists
                Rectangle {
                    id: lockedGateCard
                    width: parent.width
                    visible: !root.vm.hasValidDesign
                    implicitHeight: lockedGateCol.implicitHeight + 20
                    radius: Theme.rMd
                    color: "#FEF3C7"
                    border.width: 1
                    border.color: "#F59E0B"

                    Column {
                        id: lockedGateCol
                        anchors.fill: parent
                        anchors.margins: 10
                        spacing: 8

                        Text {
                            width: parent.width
                            text: qsTr("Step 1 · Define Factors & Levels first")
                            color: "#92400E"
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: Font.DemiBold
                        }
                        Text {
                            width: parent.width
                            wrapMode: Text.WordWrap
                            text: qsTr("Drawing tools activate once at least one Factor and Level exist (inherited from Epoch Labels or created here, saved as A1, A2, B1…).")
                            color: "#78350F"
                            font.family: Theme.fontFamily
                            font.pixelSize: 11
                        }
                        RowLayout {
                            width: parent.width
                            spacing: 6
                            Input {
                                id: gateFactorInput
                                Layout.fillWidth: true
                                Layout.preferredWidth: 1
                                implicitHeight: 30
                                placeholderText: qsTr("Factor (e.g. A)")
                            }
                            Input {
                                id: gateLevelInput
                                Layout.fillWidth: true
                                Layout.preferredWidth: 1
                                implicitHeight: 30
                                placeholderText: qsTr("Level (e.g. 1)")
                            }
                        }
                        RowLayout {
                            width: parent.width
                            spacing: 6
                            Button {
                                Layout.fillWidth: true
                                text: qsTr("Create & Activate")
                                variant: "secondary"
                                size: "sm"
                                enabled: gateFactorInput.text.trim().length > 0 && gateLevelInput.text.trim().length > 0
                                onClicked: {
                                    root.vm.quickAddFactor(gateFactorInput.text.trim(), gateLevelInput.text.trim())
                                    gateFactorInput.text = ""
                                    gateLevelInput.text = ""
                                }
                            }
                            Button {
                                text: qsTr("Design tab →")
                                variant: "secondary"
                                size: "sm"
                                onClicked: root.activeTab = 3
                            }
                        }
                    }
                }

                // 0b. Active Draw & Auto-Bind Target bar (when design exists)
                Rectangle {
                    width: parent.width
                    visible: root.vm.hasValidDesign
                    implicitHeight: targetCol.implicitHeight + 16
                    radius: Theme.rMd
                    color: Theme.bgSubtle
                    border.width: 1
                    border.color: Theme.borderDefault

                    Column {
                        id: targetCol
                        anchors.fill: parent
                        anchors.margins: 8
                        spacing: 6

                        RowLayout {
                            width: parent.width
                            spacing: 6
                            Text {
                                Layout.fillWidth: true
                                text: qsTr("Auto-bind target for new zones")
                                color: Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                            }
                            Badge {
                                text: root.vm.activeTargetCode || "—"
                                tone: "info"
                            }
                        }

                        RowLayout {
                            width: parent.width
                            spacing: 6
                            Select {
                                Layout.fillWidth: true
                                Layout.preferredWidth: 1
                                model: root.vm.factorOptions
                                currentIndex: root.optionIndexForValue(root.vm.factorOptions, root.vm.selectedFactorId)
                                onActivated: (idx) => {
                                    const opts = root.vm.factorOptions
                                    if (idx >= 0 && idx < opts.length)
                                        root.vm.selectFactor(opts[idx].value)
                                }
                            }
                            Select {
                                Layout.fillWidth: true
                                Layout.preferredWidth: 1
                                model: root.vm.levelOptions
                                currentIndex: root.optionIndexForValue(root.vm.levelOptions, root.vm.selectedLevelId)
                                onActivated: (idx) => {
                                    const opts = root.vm.levelOptions
                                    if (idx >= 0 && idx < opts.length)
                                        root.vm.selectLevel(opts[idx].value)
                                }
                            }
                        }
                    }
                }

                // 1. Zone list header + Basemap badge + quick create buttons
                Column {
                    id: zoneListHeader
                    width: parent.width
                    spacing: 4
                    RowLayout {
                        width: parent.width
                        spacing: 6
                        Text {
                            Layout.fillWidth: true
                            text: qsTr("Geofence zones")
                            elide: Text.ElideRight
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsSection
                            font.weight: Font.DemiBold
                        }
                        Button {
                            text: qsTr("+ Poly")
                            variant: "secondary"
                            size: "sm"
                            opacity: root.vm.hasValidDesign ? 1.0 : 0.48
                            onClicked: root.vm.addBlankZone("polygon")
                        }
                        Button {
                            text: qsTr("+ Circ")
                            variant: "secondary"
                            size: "sm"
                            opacity: root.vm.hasValidDesign ? 1.0 : 0.48
                            onClicked: root.vm.addBlankZone("circle")
                        }
                    }
                    Badge {
                        text: mapItem.basemapLabel || qsTr("Vector grid fallback")
                        tone: "neutral"
                    }
                }

                // Empty state
                Rectangle {
                    width: parent.width
                    height: 58
                    radius: Theme.rMd
                    color: Theme.bgSubtle
                    border.width: 1
                    border.color: Theme.borderDefault
                    visible: root.vm.geofences.length === 0 && root.vm.hasValidDesign
                    Text {
                        anchors.fill: parent
                        anchors.margins: 10
                        verticalAlignment: Text.AlignVCenter
                        wrapMode: Text.WordWrap
                        text: qsTr("Select Circle or Polygon above the map to draw a geofence, or click + Poly / + Circ.")
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }

                // Zone list cards
                Column {
                    width: parent.width
                    spacing: 6

                    Repeater {
                        model: root.vm.geofences
                        delegate: Rectangle {
                            required property var modelData
                            readonly property bool isSel: String(modelData.zone_id || "") === root.vm.selectedZoneId
                            width: parent.width
                            height: 48
                            radius: Theme.rMd
                            color: isSel ? Theme.primarySubtle : Theme.bgSurface
                            border.width: 1
                            border.color: isSel ? Theme.primaryBorder : Theme.borderDefault

                            TapHandler {
                                onTapped: root.vm.selectZone(modelData.zone_id)
                            }

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: Theme.sp2 + 2
                                anchors.rightMargin: Theme.sp2 + 2
                                spacing: Theme.sp2

                                Rectangle {
                                    width: 10; height: 10; radius: 3
                                    color: modelData.color_hex || Theme.primary
                                }

                                Column {
                                    Layout.fillWidth: true
                                    spacing: 1
                                    RowLayout {
                                        width: parent.width
                                        spacing: 6
                                        Text {
                                            Layout.fillWidth: true
                                            text: modelData.name || modelData.zone_id
                                            elide: Text.ElideRight
                                            color: isSel ? Theme.primary : Theme.textPrimary
                                            font.family: Theme.fontFamily
                                            font.pixelSize: Theme.fsLabel
                                            font.weight: Font.DemiBold
                                        }
                                        Badge {
                                            text: modelData.shapeTag || modelData.shape
                                            tone: isSel ? "info" : "neutral"
                                        }
                                    }
                                    Text {
                                        width: parent.width
                                        text: modelData.bindSummary || qsTr("Unassigned")
                                        elide: Text.ElideRight
                                        color: Theme.textSecondary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: 11
                                    }
                                }

                                Text {
                                    text: "×"
                                    color: delZoneHover.hovered ? Theme.danger : Theme.textMuted
                                    font.family: Theme.fontFamily
                                    font.pixelSize: 15
                                    font.weight: Font.DemiBold
                                    HoverHandler { id: delZoneHover }
                                    TapHandler { onTapped: root.vm.deleteZone(modelData.zone_id) }
                                }
                            }
                        }
                    }
                }

                Rectangle {
                    width: parent.width; height: 1; color: Theme.borderDefault
                    visible: root.vm.selectedZone && !!root.vm.selectedZone.zone_id
                }

                // 2. Selected Zone Details & Factor/Level binding + Coordinates + Thresholds
                Column {
                    id: selectedEditor
                    width: parent.width
                    spacing: Theme.sp3
                    visible: root.vm.selectedZone && !!root.vm.selectedZone.zone_id
                    readonly property var zoneData: root.vm.selectedZone || ({})

                    // Selected zone name input
                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp2
                        Text {
                            text: qsTr("Zone name")
                            color: Theme.textSecondary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                        Input {
                            id: zoneNameInput
                            Layout.fillWidth: true
                            implicitHeight: 30
                            text: selectedEditor.zoneData.name || ""
                            placeholderText: qsTr("Intersection / Road name")
                            onAccepted: root.vm.updateSelectedZoneName(text)
                            onActiveFocusChanged: {
                                if (!activeFocus && text !== (selectedEditor.zoneData.name || ""))
                                    root.vm.updateSelectedZoneName(text)
                            }
                        }
                        Badge {
                            text: qsTr("Prio %1").arg(selectedEditor.zoneData.priority !== undefined ? selectedEditor.zoneData.priority : 1)
                            tone: "neutral"
                        }
                    }

                    // Factor & Level Select dropdowns + inline + New
                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp2

                        Column {
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1
                            spacing: 3
                            RowLayout {
                                width: parent.width
                                Text { Layout.fillWidth: true; text: qsTr("Factor"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                                Text {
                                    text: root.newFactorOpen ? qsTr("Close") : qsTr("+ New")
                                    color: Theme.primary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: 11
                                    font.weight: Font.DemiBold
                                    TapHandler {
                                        onTapped: {
                                            root.newFactorOpen = !root.newFactorOpen
                                            if (root.newFactorOpen) root.newLevelOpen = false
                                        }
                                    }
                                }
                            }
                            Select {
                                width: parent.width
                                model: root.vm.factorOptions
                                currentIndex: root.optionIndexForValue(root.vm.factorOptions, selectedEditor.zoneData.factor_id)
                                onActivated: (idx) => {
                                    const opts = root.vm.factorOptions
                                    if (idx >= 0 && idx < opts.length)
                                        root.vm.updateSelectedZoneBinding(opts[idx].value, "")
                                }
                            }
                        }

                        Column {
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1
                            spacing: 3
                            RowLayout {
                                width: parent.width
                                Text { Layout.fillWidth: true; text: qsTr("Level"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                                Text {
                                    text: root.newLevelOpen ? qsTr("Close") : qsTr("+ New")
                                    color: Theme.primary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: 11
                                    font.weight: Font.DemiBold
                                    visible: root.vm.factorOptions.length > 0
                                    TapHandler {
                                        onTapped: {
                                            root.newLevelOpen = !root.newLevelOpen
                                            if (root.newLevelOpen) root.newFactorOpen = false
                                        }
                                    }
                                }
                            }
                            Select {
                                width: parent.width
                                model: root.vm.levelOptionsForSelectedZone
                                currentIndex: root.optionIndexForValue(root.vm.levelOptionsForSelectedZone, selectedEditor.zoneData.level_id)
                                onActivated: (idx) => {
                                    const opts = root.vm.levelOptionsForSelectedZone
                                    if (idx >= 0 && idx < opts.length) {
                                        const fid = String(selectedEditor.zoneData.factor_id || (root.vm.factorOptions[0] ? root.vm.factorOptions[0].value : ""))
                                        root.vm.updateSelectedZoneBinding(fid, opts[idx].value)
                                    }
                                }
                            }
                        }
                    }

                    // Inline quick-add Factor card
                    Rectangle {
                        width: parent.width
                        height: 44
                        radius: Theme.rSm
                        color: Theme.bgSubtle
                        border.width: 1
                        border.color: Theme.primaryBorder
                        visible: root.newFactorOpen

                        RowLayout {
                            anchors.fill: parent
                            anchors.margins: 6
                            spacing: 6
                            Input {
                                id: quickFactorInput
                                Layout.fillWidth: true
                                implicitHeight: 30
                                placeholderText: qsTr("Factor name (e.g. Road Type)")
                                onAccepted: {
                                    if (text.trim().length > 0) {
                                        root.vm.quickAddFactor(text.trim(), "Level 1")
                                        text = ""
                                        root.newFactorOpen = false
                                    }
                                }
                            }
                            Button {
                                text: qsTr("Add")
                                variant: "secondary"
                                size: "sm"
                                enabled: quickFactorInput.text.trim().length > 0
                                onClicked: {
                                    root.vm.quickAddFactor(quickFactorInput.text.trim(), "Level 1")
                                    quickFactorInput.text = ""
                                    root.newFactorOpen = false
                                }
                            }
                        }
                    }

                    // Inline quick-add Level card
                    Rectangle {
                        width: parent.width
                        height: 44
                        radius: Theme.rSm
                        color: Theme.bgSubtle
                        border.width: 1
                        border.color: Theme.primaryBorder
                        visible: root.newLevelOpen

                        RowLayout {
                            anchors.fill: parent
                            anchors.margins: 6
                            spacing: 6
                            Input {
                                id: quickLevelInput
                                Layout.fillWidth: true
                                implicitHeight: 30
                                placeholderText: qsTr("New level name (e.g. School Zone)")
                                onAccepted: {
                                    const fid = String(selectedEditor.zoneData.factor_id || root.vm.selectedFactorId || "")
                                    if (fid && text.trim().length > 0) {
                                        root.vm.quickAddLevel(fid, text.trim())
                                        text = ""
                                        root.newLevelOpen = false
                                    }
                                }
                            }
                            Button {
                                text: qsTr("Add")
                                variant: "secondary"
                                size: "sm"
                                enabled: quickLevelInput.text.trim().length > 0
                                onClicked: {
                                    const fid = String(selectedEditor.zoneData.factor_id || root.vm.selectedFactorId || "")
                                    if (fid) {
                                        root.vm.quickAddLevel(fid, quickLevelInput.text.trim())
                                        quickLevelInput.text = ""
                                        root.newLevelOpen = false
                                    }
                                }
                            }
                        }
                    }

                    // 3a. Circle Coordinates Editor (Center Lat, Center Lon, Radius m)
                    Column {
                        width: parent.width
                        spacing: 6
                        visible: selectedEditor.zoneData.shape === "circle"

                        Text {
                            text: qsTr("Circle center & radius (WGS84 / m)")
                            color: Theme.textSecondary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            font.weight: Font.DemiBold
                        }

                        RowLayout {
                            width: parent.width
                            spacing: 4
                            Rectangle {
                                Layout.fillWidth: true; height: 28; radius: 4; color: Theme.bgSurface; border.width: 1; border.color: Theme.borderDefault
                                TextInput {
                                    id: circLatInput
                                    anchors.fill: parent; anchors.leftMargin: 7; anchors.rightMargin: 7
                                    verticalAlignment: TextInput.AlignVCenter
                                    color: Theme.textPrimary; font.family: Theme.fontMono; font.pixelSize: 11; clip: true
                                    text: selectedEditor.zoneData.center ? Number(selectedEditor.zoneData.center.lat).toFixed(6) : "0.000000"
                                    onEditingFinished: root.vm.updateSelectedZoneCenter(text, circLonInput.text)
                                }
                            }
                            Rectangle {
                                Layout.fillWidth: true; height: 28; radius: 4; color: Theme.bgSurface; border.width: 1; border.color: Theme.borderDefault
                                TextInput {
                                    id: circLonInput
                                    anchors.fill: parent; anchors.leftMargin: 7; anchors.rightMargin: 7
                                    verticalAlignment: TextInput.AlignVCenter
                                    color: Theme.textPrimary; font.family: Theme.fontMono; font.pixelSize: 11; clip: true
                                    text: selectedEditor.zoneData.center ? Number(selectedEditor.zoneData.center.lon).toFixed(6) : "0.000000"
                                    onEditingFinished: root.vm.updateSelectedZoneCenter(circLatInput.text, text)
                                }
                            }
                            Rectangle {
                                width: 68; height: 28; radius: 4; color: Theme.bgSurface; border.width: 1; border.color: Theme.borderDefault
                                TextInput {
                                    id: circRadiusInput
                                    anchors.fill: parent; anchors.leftMargin: 7; anchors.rightMargin: 18
                                    verticalAlignment: TextInput.AlignVCenter
                                    color: Theme.textPrimary; font.family: Theme.fontMono; font.pixelSize: 11; clip: true
                                    text: String(Math.round(Number(selectedEditor.zoneData.radius_m || 50)))
                                    onEditingFinished: root.vm.updateSelectedZoneRadius(text)
                                }
                                Text {
                                    anchors.right: parent.right; anchors.rightMargin: 6; anchors.verticalCenter: parent.verticalCenter
                                    text: "m"; color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 10
                                }
                            }
                        }
                    }

                    // 3b. Polygon Editable GPS Coordinates Table
                    Column {
                        width: parent.width
                        spacing: 6
                        visible: selectedEditor.zoneData.shape === "polygon"

                        RowLayout {
                            width: parent.width
                            spacing: 6
                            Text {
                                Layout.fillWidth: true
                                text: qsTr("Vertices (WGS84 Lat / Lon)")
                                color: Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                                font.weight: Font.DemiBold
                            }
                            Text {
                                text: qsTr("+ Pt")
                                color: Theme.primary
                                font.family: Theme.fontFamily
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                                TapHandler { onTapped: root.vm.addVertexToSelectedZone() }
                            }
                            Text {
                                text: qsTr("·")
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: 11
                            }
                            Text {
                                text: root.pasteCoordsOpen ? qsTr("Hide paste") : qsTr("Paste")
                                color: Theme.primary
                                font.family: Theme.fontFamily
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                                TapHandler { onTapped: root.pasteCoordsOpen = !root.pasteCoordsOpen }
                            }
                        }

                        // Collapsible multi-line coordinate paste box
                        Rectangle {
                            width: parent.width
                            height: 82
                            radius: Theme.rSm
                            color: Theme.bgSubtle
                            border.width: 1
                            border.color: Theme.primaryBorder
                            visible: root.pasteCoordsOpen

                            ColumnLayout {
                                anchors.fill: parent
                                anchors.margins: 6
                                spacing: 4
                                Rectangle {
                                    Layout.fillWidth: true
                                    Layout.fillHeight: true
                                    radius: 4
                                    color: Theme.bgSurface
                                    border.width: 1
                                    border.color: Theme.borderDefault
                                    Flickable {
                                        anchors.fill: parent
                                        anchors.margins: 4
                                        clip: true
                                        contentWidth: width
                                        contentHeight: pasteEdit.paintedHeight
                                        TextEdit {
                                            id: pasteEdit
                                            width: parent.width
                                            color: Theme.textPrimary
                                            font.family: Theme.fontMono
                                            font.pixelSize: 11
                                            wrapMode: TextEdit.Wrap
                                            text: ""
                                        }
                                    }
                                }
                                RowLayout {
                                    Layout.fillWidth: true
                                    Text {
                                        Layout.fillWidth: true
                                        text: qsTr("lat, lon per line")
                                        color: Theme.textMuted
                                        font.family: Theme.fontFamily
                                        font.pixelSize: 10
                                    }
                                    Button {
                                        text: qsTr("Apply")
                                        variant: "secondary"
                                        size: "sm"
                                        onClicked: {
                                            root.vm.pasteVerticesToSelectedZone(pasteEdit.text)
                                            root.pasteCoordsOpen = false
                                        }
                                    }
                                }
                            }
                        }

                        Column {
                            width: parent.width
                            spacing: 4

                            Repeater {
                                model: selectedEditor.zoneData.vertices || []
                                delegate: RowLayout {
                                    required property var modelData
                                    required property int index
                                    readonly property bool activePt: index === root.vm.selectedVertexIndex
                                    width: parent.width
                                    spacing: 4

                                    Rectangle {
                                        width: 24; height: 26; radius: 4
                                        color: activePt ? "#E4EFF5" : Theme.bgSubtle
                                        border.width: 1
                                        border.color: activePt ? "#5E9BB8" : "transparent"
                                        Text {
                                            anchors.centerIn: parent
                                            text: "P" + (index + 1)
                                            color: activePt ? "#3A6F8A" : Theme.textSecondary
                                            font.family: Theme.fontFamily
                                            font.pixelSize: 11
                                            font.weight: Font.DemiBold
                                        }
                                        TapHandler {
                                            onTapped: root.vm.selectVertex(selectedEditor.zoneData.zone_id, index)
                                        }
                                    }
                                    Rectangle {
                                        Layout.fillWidth: true
                                        height: 26
                                        radius: 4
                                        color: Theme.bgSurface
                                        border.width: 1
                                        border.color: activePt ? Theme.primary : Theme.borderDefault
                                        TextInput {
                                            id: vLatInput
                                            anchors.fill: parent
                                            anchors.leftMargin: 7
                                            anchors.rightMargin: 4
                                            verticalAlignment: TextInput.AlignVCenter
                                            color: Theme.textPrimary
                                            font.family: Theme.fontMono
                                            font.pixelSize: 11
                                            clip: true
                                            text: Number(modelData.lat).toFixed(6)
                                            onActiveFocusChanged: {
                                                if (activeFocus) root.vm.selectVertex(selectedEditor.zoneData.zone_id, index)
                                            }
                                            onEditingFinished: root.vm.updateSelectedZoneVertex(index, text, vLonInput.text)
                                        }
                                    }
                                    Rectangle {
                                        Layout.fillWidth: true
                                        height: 26
                                        radius: 4
                                        color: Theme.bgSurface
                                        border.width: 1
                                        border.color: activePt ? Theme.primary : Theme.borderDefault
                                        TextInput {
                                            id: vLonInput
                                            anchors.fill: parent
                                            anchors.leftMargin: 7
                                            anchors.rightMargin: 4
                                            verticalAlignment: TextInput.AlignVCenter
                                            color: Theme.textPrimary
                                            font.family: Theme.fontMono
                                            font.pixelSize: 11
                                            clip: true
                                            text: Number(modelData.lon).toFixed(6)
                                            onActiveFocusChanged: {
                                                if (activeFocus) root.vm.selectVertex(selectedEditor.zoneData.zone_id, index)
                                            }
                                            onEditingFinished: root.vm.updateSelectedZoneVertex(index, vLatInput.text, text)
                                        }
                                    }
                                    Text {
                                        text: "×"
                                        color: (selectedEditor.zoneData.vertices || []).length > 3 ? Theme.textMuted : Theme.borderDefault
                                        font.family: Theme.fontFamily
                                        font.pixelSize: 13
                                        TapHandler {
                                            enabled: (selectedEditor.zoneData.vertices || []).length > 3
                                            onTapped: root.vm.removeVertexFromSelectedZone(index)
                                        }
                                    }
                                }
                            }
                        }
                    }

                    // 4. Matching thresholds & priority (editable micro cells)
                    RowLayout {
                        width: parent.width
                        spacing: 6

                        function applyRules() {
                            root.vm.updateSelectedZoneRules(
                                root.commitCoordNumber(dwellIn.text, Number(selectedEditor.zoneData.min_dwell_ms || 0) / 1000.0),
                                root.commitCoordNumber(gapIn.text, Number(selectedEditor.zoneData.gap_merge_ms || 0) / 1000.0),
                                root.commitCoordNumber(bufIn.text, Number(selectedEditor.zoneData.buffer_m || 0)),
                                Math.max(1, Math.round(root.commitCoordNumber(prioIn.text, Number(selectedEditor.zoneData.priority || 1))))
                            )
                        }

                        Rectangle {
                            Layout.fillWidth: true; height: 42; radius: Theme.rSm; color: Theme.bgSubtle
                            Column {
                                anchors.centerIn: parent; width: parent.width - 8; spacing: 1
                                Text { anchors.horizontalCenter: parent.horizontalCenter; text: qsTr("MIN DWELL(s)"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 9; font.weight: Font.DemiBold }
                                TextInput {
                                    id: dwellIn
                                    width: parent.width; horizontalAlignment: TextInput.AlignHCenter
                                    color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold
                                    text: (Number(selectedEditor.zoneData.min_dwell_ms || 0) / 1000.0).toFixed(1)
                                    onEditingFinished: parent.parent.parent.applyRules()
                                }
                            }
                        }
                        Rectangle {
                            Layout.fillWidth: true; height: 42; radius: Theme.rSm; color: Theme.bgSubtle
                            Column {
                                anchors.centerIn: parent; width: parent.width - 8; spacing: 1
                                Text { anchors.horizontalCenter: parent.horizontalCenter; text: qsTr("MERGE(s)"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 9; font.weight: Font.DemiBold }
                                TextInput {
                                    id: gapIn
                                    width: parent.width; horizontalAlignment: TextInput.AlignHCenter
                                    color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold
                                    text: (Number(selectedEditor.zoneData.gap_merge_ms || 0) / 1000.0).toFixed(1)
                                    onEditingFinished: parent.parent.parent.applyRules()
                                }
                            }
                        }
                        Rectangle {
                            Layout.fillWidth: true; height: 42; radius: Theme.rSm; color: Theme.bgSubtle
                            Column {
                                anchors.centerIn: parent; width: parent.width - 8; spacing: 1
                                Text { anchors.horizontalCenter: parent.horizontalCenter; text: qsTr("BUF(m)"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 9; font.weight: Font.DemiBold }
                                TextInput {
                                    id: bufIn
                                    width: parent.width; horizontalAlignment: TextInput.AlignHCenter
                                    color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold
                                    text: String(Math.round(Number(selectedEditor.zoneData.buffer_m || 0)))
                                    onEditingFinished: parent.parent.parent.applyRules()
                                }
                            }
                        }
                        Rectangle {
                            Layout.fillWidth: true; height: 42; radius: Theme.rSm; color: Theme.bgSubtle
                            Column {
                                anchors.centerIn: parent; width: parent.width - 8; spacing: 1
                                Text { anchors.horizontalCenter: parent.horizontalCenter; text: qsTr("PRIO"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 9; font.weight: Font.DemiBold }
                                TextInput {
                                    id: prioIn
                                    width: parent.width; horizontalAlignment: TextInput.AlignHCenter
                                    color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold
                                    text: String(selectedEditor.zoneData.priority !== undefined ? selectedEditor.zoneData.priority : 1)
                                    onEditingFinished: parent.parent.parent.applyRules()
                                }
                            }
                        }
                    }
                }
            },

            // ==================== TAB 1: MANUAL FRAME BACKUP ====================
            Column {
                width: parent ? parent.width : 316
                visible: root.vm.inspectorTab === 1
                spacing: Theme.sp3

                Rectangle {
                    width: parent.width
                    height: 44
                    radius: Theme.rMd
                    color: Theme.primarySubtle
                    border.width: 1
                    border.color: Theme.primaryBorder
                    Text {
                        anchors.fill: parent
                        anchors.margins: 8
                        verticalAlignment: Text.AlignVCenter
                        wrapMode: Text.WordWrap
                        text: qsTr("Manual frame backup: add or override frame ranges alongside GPS auto-computed epochs.")
                        color: Theme.primary
                        font.family: Theme.fontFamily
                        font.pixelSize: 11
                    }
                }

                RowLayout {
                    id: manualFrameRange
                    width: parent.width
                    spacing: Theme.sp2
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: 4
                        Text { text: qsTr("START FRAME"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 11; font.weight: Font.DemiBold }
                        Stepper {
                            width: parent.width
                            from: 0
                            to: Math.max(0, root.vm.totalFrames - 1)
                            value: root.vm.startFrame
                            onValueModified: (v) => root.vm.setStartFrame(v)
                        }
                    }
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: 4
                        Text { text: qsTr("END FRAME"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 11; font.weight: Font.DemiBold }
                        Stepper {
                            width: parent.width
                            from: 0
                            to: Math.max(0, root.vm.totalFrames - 1)
                            value: root.vm.endFrame
                            onValueModified: (v) => root.vm.setEndFrame(v)
                        }
                    }
                }

                RowLayout {
                    id: manualFactorLevel
                    width: parent.width
                    spacing: Theme.sp2
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: 4
                        RowLayout {
                            width: parent.width
                            Text { Layout.fillWidth: true; text: qsTr("Factor"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                            Text {
                                text: root.newFactorOpen ? qsTr("Close") : qsTr("+ New")
                                color: Theme.primary
                                font.family: Theme.fontFamily
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                                TapHandler { onTapped: root.newFactorOpen = !root.newFactorOpen }
                            }
                        }
                        Select {
                            width: parent.width
                            model: root.vm.factorOptions
                            currentIndex: root.optionIndexForValue(root.vm.factorOptions, root.vm.selectedFactorId)
                            onActivated: (idx) => {
                                const opts = root.vm.factorOptions
                                if (idx >= 0 && idx < opts.length)
                                    root.vm.selectFactor(opts[idx].value)
                            }
                        }
                    }
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: 4
                        RowLayout {
                            width: parent.width
                            Text { Layout.fillWidth: true; text: qsTr("Level"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                            Text {
                                text: root.newLevelOpen ? qsTr("Close") : qsTr("+ New")
                                color: Theme.primary
                                font.family: Theme.fontFamily
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                                visible: root.vm.factorOptions.length > 0
                                TapHandler { onTapped: root.newLevelOpen = !root.newLevelOpen }
                            }
                        }
                        Select {
                            width: parent.width
                            model: root.vm.levelOptions
                            currentIndex: root.optionIndexForValue(root.vm.levelOptions, root.vm.selectedLevelId)
                            onActivated: (idx) => {
                                const opts = root.vm.levelOptions
                                if (idx >= 0 && idx < opts.length)
                                    root.vm.selectLevel(opts[idx].value)
                            }
                        }
                    }
                }

                Rectangle {
                    width: parent.width
                    height: 44
                    radius: Theme.rSm
                    color: Theme.bgSubtle
                    border.width: 1
                    border.color: Theme.primaryBorder
                    visible: root.newFactorOpen
                    RowLayout {
                        anchors.fill: parent
                        anchors.margins: 6
                        spacing: 6
                        Input {
                            id: manualQuickFactorInput
                            Layout.fillWidth: true
                            implicitHeight: 30
                            placeholderText: qsTr("Factor name")
                            onAccepted: {
                                if (text.trim().length > 0) {
                                    root.vm.quickAddFactor(text.trim(), "Level 1")
                                    text = ""
                                    root.newFactorOpen = false
                                }
                            }
                        }
                        Button {
                            text: qsTr("Add")
                            variant: "secondary"
                            size: "sm"
                            enabled: manualQuickFactorInput.text.trim().length > 0
                            onClicked: {
                                root.vm.quickAddFactor(manualQuickFactorInput.text.trim(), "Level 1")
                                manualQuickFactorInput.text = ""
                                root.newFactorOpen = false
                            }
                        }
                    }
                }

                Rectangle {
                    width: parent.width
                    height: 44
                    radius: Theme.rSm
                    color: Theme.bgSubtle
                    border.width: 1
                    border.color: Theme.primaryBorder
                    visible: root.newLevelOpen
                    RowLayout {
                        anchors.fill: parent
                        anchors.margins: 6
                        spacing: 6
                        Input {
                            id: manualQuickLevelInput
                            Layout.fillWidth: true
                            implicitHeight: 30
                            placeholderText: qsTr("New level name")
                            onAccepted: {
                                const fid = String(root.vm.selectedFactorId || "")
                                if (fid && text.trim().length > 0) {
                                    root.vm.quickAddLevel(fid, text.trim())
                                    text = ""
                                    root.newLevelOpen = false
                                }
                            }
                        }
                        Button {
                            text: qsTr("Add")
                            variant: "secondary"
                            size: "sm"
                            enabled: manualQuickLevelInput.text.trim().length > 0
                            onClicked: {
                                const fid = String(root.vm.selectedFactorId || "")
                                if (fid) {
                                    root.vm.quickAddLevel(fid, manualQuickLevelInput.text.trim())
                                    manualQuickLevelInput.text = ""
                                    root.newLevelOpen = false
                                }
                            }
                        }
                    }
                }

                Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                RowLayout {
                    width: parent.width
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("Computed & saved epochs")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                    Badge { text: String(root.vm.savedSectionsWithOrigin.length); tone: "neutral" }
                }

                Column {
                    width: parent.width
                    spacing: 6
                    Repeater {
                        model: root.vm.savedSectionsWithOrigin
                        delegate: RowLayout {
                            required property var modelData
                            width: parent.width
                            spacing: 6
                            StatusDot { status: modelData.origin === "GPS" ? "ready" : "done" }
                            Text {
                                Layout.fillWidth: true
                                text: modelData.label
                                elide: Text.ElideRight
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                                font.weight: Font.Medium
                            }
                            Badge { text: modelData.origin; tone: modelData.originTone || "neutral" }
                            Text {
                                text: modelData.range
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: 11
                                font.features: { "tnum": 1 }
                            }
                            Text {
                                text: "×"
                                color: delSecHover.hovered ? Theme.danger : Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: 13
                                HoverHandler { id: delSecHover }
                                TapHandler { onTapped: root.vm.deleteSection(modelData.id) }
                            }
                        }
                    }
                }
            }
        ]

        inspectorFooter: Column {
            width: wb.inspectorWidth - 1
            spacing: 6

            Text {
                x: Theme.sp4
                width: parent.width - 2 * Theme.sp4
                visible: root.vm.inspectorTab === 0
                text: {
                    if (root.vm.geofenceComputeStatus)
                        return root.vm.geofenceComputeStatus
                    const n = root.vm.checkedIndexes.length
                    return n > 0
                        ? qsTr("Target: %1 checked recording(s) · auto-compute").arg(n)
                        : qsTr("Check one or more recordings on the left to compute")
                }
                elide: Text.ElideRight
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: 11
            }

            Button {
                id: computeButton
                x: Theme.sp4
                width: parent.width - 2 * Theme.sp4
                text: root.vm.inspectorTab === 0
                      ? (root.vm.geofenceComputing
                         ? qsTr("Computing Epochs...")
                         : (root.vm.checkedIndexes.length > 0
                            ? qsTr("Compute Epochs · %1 recording(s)").arg(root.vm.checkedIndexes.length)
                            : qsTr("Compute Epochs from Geofences")))
                      : qsTr("Save manual interval")
                variant: "primary"
                opacity: root.vm.inspectorTab === 0
                         ? ((root.vm.hasValidDesign && root.vm.geofences.length > 0 && !root.vm.geofenceComputing) ? 1.0 : 0.52)
                         : 1.0
                enabled: root.vm.inspectorTab === 0
                         ? (!root.vm.geofenceComputing && (!root.vm.hasValidDesign || root.vm.geofences.length > 0))
                         : root.vm.canSave
                blocked: root.vm.inspectorTab === 0 ? !root.vm.hasValidDesign : root.vm.saveBlocked
                onClicked: {
                    if (root.vm.inspectorTab === 0)
                        root.vm.computeEpochsFromGeofences()
                    else
                        root.vm.saveEpoch()
                }
            }
        }
    }

    // Workflow guard hints: frames what has to be done first (vm.guardKey).
    GuardHint {
        vm: root.vm
        recordList: root.vm.guardKey === "select_records" ? recordList : null
        target: ({
            "need_design": lockedGateCard,
            "finalized": finalizeButton,
            "no_design": manualFactorLevel,
            "pick_level": manualFactorLevel,
            "frame_order": manualFrameRange,
            "frame_range": manualFrameRange,
            "no_sections": computeButton
        })[root.vm.guardKey] || null
        placement: root.vm.guardKey === "select_records" ? "auto" : (root.vm.guardKey === "finalized" ? "bottom" : "left")
    }

    // Onboarding tour anchors (viewmodels/guide/gps_epoch.py).
    GuideTarget { key: "gpsEpoch.tabs"; target: gpsTabs }
    GuideTarget { key: "gpsEpoch.design"; target: geofenceColumn }
    GuideTarget { key: "gpsEpoch.map"; target: mapFrame }
    GuideTarget { key: "gpsEpoch.tools"; target: toolStrip }
    GuideTarget { key: "gpsEpoch.pip"; target: pipChip }
    GuideTarget { key: "gpsEpoch.zones"; target: zoneListHeader }
    GuideTarget { key: "gpsEpoch.recordList"; target: recordList }
    GuideTarget { key: "gpsEpoch.compute"; target: computeButton }
    GuideTarget { key: "gpsEpoch.manual"; target: inspectorModeSwitch }
}

import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components
import "templates" as Templates

// Workbench page 9 (GPS Epoch): interactive offline/hybrid map + CAD geofence
// drawing + factor/level automation + Picture-in-Picture scene video + manual frame backup.
Item {
    id: root

    required property var vm
    property int activeTab: 1
    // In-page guard action "Add factor" (GpsEpochViewModel._guard_action).
    Connections {
        target: root.vm
        function onGuardLocalAction(name) {
            if (name === "add-factor")
                (root.vm.inspectorTab === 0 ? bindFactorSelect : manualFactorSelect).openForAdding()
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
        // Same width as the Frame and Review tabs, so switching tabs does not move the layout.
        inspectorWidth: root.activeTab === 1 ? Theme.inspectorW : 0


        headerActions: RowLayout {
            // One row, every item centred on the same line. Speed and heading
            // live on the map, next to the vehicle position.
            anchors.verticalCenter: parent ? parent.verticalCenter : undefined
            spacing: Theme.sp2

            HeaderStats {
                visible: root.activeTab === 1
                Layout.leftMargin: Theme.sp2
                Layout.rightMargin: Theme.sp2
                items: [
                    { label: qsTr("ZONES"), value: root.vm.geofences.length },
                    { label: qsTr("AUTO EPOCHS"), value: root.vm.previewCandidateCount, tone: "primary" }
                ]
            }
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
                                    radius: Theme.rSm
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
                                radius: Theme.rSm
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
                                radius: Theme.rSm
                                implicitWidth: delRow.implicitWidth + 12
                                color: delHover.hovered ? Theme.bgSubtle : "transparent"
                                Row {
                                    id: delRow
                                    anchors.centerIn: parent
                                    spacing: 4
                                    Icon {
                                        anchors.verticalCenter: parent.verticalCenter
                                        name: mapItem.drawingVertexCount > 0 ? "x" : "trash"
                                        size: 12
                                        color: mapItem.drawingVertexCount > 0 || root.vm.selectedZoneId !== "" ? Theme.danger : Theme.textMuted
                                    }
                                    Text {
                                        id: delTxt
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: mapItem.drawingVertexCount > 0 ? qsTr("Cancel") : qsTr("Del")
                                        color: mapItem.drawingVertexCount > 0 || root.vm.selectedZoneId !== "" ? Theme.textPrimary : Theme.textMuted
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsCaption
                                    }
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
                                width: 8; height: 8; radius: height / 2
                                anchors.verticalCenter: parent.verticalCenter
                                color: !root.vm.hasValidDesign ? Theme.danger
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

                        VideoLoadingOverlay {
                            active: root.vm.videoLoading
                            text: qsTr("Loading video…")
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
                            width: Math.max(88, speedColumn.implicitWidth + 24); height: 46; radius: Theme.rMd; color: "#F8FFFFFF"; border.width: 1; border.color: Theme.borderDefault
                            Column {
                                id: speedColumn
                                anchors.centerIn: parent
                                Text { text: qsTr("SPEED · HEADING"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold; font.capitalization: Theme.groupCapitalization }
                                Text { text: root.vm.speedText + " · " + root.vm.headingText; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Theme.weightSemibold; font.features: { "tnum": 1 } }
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
                    laneSet: root.vm.timelineLaneSet
                    duration: root.vm.durationSeconds
                    position: root.vm.currentTimeSeconds
                    defaultSpan: 15
                    onSeekRequested: (sec) => root.vm.seekSeconds(sec)
                }
            }
        }

        // Top: the zone list and the selected zone (or the saved epochs in Manual frame),
        // filling the room. Bottom (inspectorControls): the rules of the selected zone and
        // the auto-bind target (or the manual interval), kept on the bottom edge.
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
                    color: Theme.bgSubtle
                    border.width: 1
                    border.color: Theme.borderDefault

                    Column {
                        id: lockedGateCol
                        anchors.fill: parent
                        anchors.margins: 10
                        spacing: 8

                        Row {
                            width: parent.width
                            spacing: 6
                            Icon {
                                anchors.verticalCenter: parent.verticalCenter
                                name: "alert"
                                size: 14
                                color: Theme.warning
                            }
                            Text {
                                width: parent.width - 20
                                anchors.verticalCenter: parent.verticalCenter
                                text: qsTr("Step 1 · Define Factors & Levels first")
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                                font.weight: Font.DemiBold
                            }
                        }
                        Text {
                            width: parent.width
                            wrapMode: Text.WordWrap
                            text: qsTr("Drawing starts once a factor has a level. Add them with + at the bottom of the two lists below; Frame Epoch uses the same ones, coded A1, A2, B1…")
                            color: Theme.textSecondary
                            font.family: Theme.fontFamily
                            font.pixelSize: 11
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

                // Zone list cards: fill the room above the settings at the bottom
                Flickable {
                    id: zoneListFlick
                    objectName: "zoneList"
                    visible: root.vm.geofences.length > 0
                    readonly property real freeHeight: wb.inspectorTopRoom - inspectorModeSwitch.height - Theme.sp4
                        - (geofenceColumn.implicitHeight - height)
                    width: parent.width
                    height: Math.max(Math.min(zoneListCol.implicitHeight, 156), freeHeight)
                    contentWidth: width
                    contentHeight: zoneListCol.implicitHeight
                    clip: true
                    boundsBehavior: Flickable.StopAtBounds

                    Column {
                        id: zoneListCol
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
                }

                Rectangle {
                    width: parent.width; height: 1; color: Theme.borderDefault
                    visible: root.vm.selectedZone && !!root.vm.selectedZone.zone_id
                }

                // 2. Selected zone: its name and the factor and level it binds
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
                            Text { text: qsTr("Factor"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                            Select {
                                id: zoneFactorSelect
                                width: parent.width
                                model: root.vm.factorOptions
                                currentIndex: root.optionIndexForValue(root.vm.factorOptions, selectedEditor.zoneData.factor_id)
                                placeholderText: qsTr("Factor")
                                manageable: true
                                busy: root.vm.designBusy
                                menuMinWidth: 230
                                addLabel: qsTr("Add factor")
                                addPlaceholder: qsTr("Factor name, e.g. Road type")
                                removeTooltip: qsTr("Remove factor")
                                onActivated: (idx) => {
                                    const opts = root.vm.factorOptions
                                    if (idx >= 0 && idx < opts.length)
                                        root.vm.updateSelectedZoneBinding(opts[idx].value, "")
                                }
                                onAddRequested: (name) => root.vm.addFactor(name, "zone")
                                onRemoveRequested: (idx) => {
                                    designRemovalDialog.setOrigin(zoneFactorSelect)
                                    root.vm.removeFactor(root.vm.factorOptions[idx].value)
                                }
                            }
                        }

                        Column {
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1
                            spacing: 3
                            Text { text: qsTr("Level"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                            Select {
                                id: zoneLevelSelect
                                width: parent.width
                                enabled: String(selectedEditor.zoneData.factor_id || "") !== ""
                                model: root.vm.levelOptionsForSelectedZone
                                currentIndex: root.optionIndexForValue(root.vm.levelOptionsForSelectedZone, selectedEditor.zoneData.level_id)
                                placeholderText: qsTr("Level")
                                manageable: true
                                busy: root.vm.designBusy
                                menuAlign: "right"
                                menuMinWidth: 230
                                addLabel: qsTr("Add level")
                                addPlaceholder: qsTr("Level name, e.g. Highway")
                                removeTooltip: qsTr("Remove level")
                                onAddRequested: (name) => root.vm.addLevel(String(selectedEditor.zoneData.factor_id || ""), name, "zone")
                                onRemoveRequested: (idx) => {
                                    designRemovalDialog.setOrigin(zoneLevelSelect)
                                    root.vm.removeLevel(String(selectedEditor.zoneData.factor_id || ""), root.vm.levelOptionsForSelectedZone[idx].value)
                                }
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
                }
            },

            // ==================== TAB 1: MANUAL FRAME BACKUP ====================
            Column {
                id: manualTopColumn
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

                Flickable {
                    id: manualSavedFlick
                    objectName: "manualSavedList"
                    readonly property real freeHeight: wb.inspectorTopRoom - inspectorModeSwitch.height - Theme.sp4
                        - (manualTopColumn.implicitHeight - height)
                    width: parent.width
                    height: Math.max(Math.min(manualSavedCol.implicitHeight, 120), freeHeight)
                    contentWidth: width
                    contentHeight: manualSavedCol.implicitHeight
                    clip: true
                    boundsBehavior: Flickable.StopAtBounds

                    Column {
                        id: manualSavedCol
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
            }
        ]

        // Dense settings tray: white rule cells, the auto-bind lists without their own
        // card (the tray is the frame), small controls.
        inspectorControls: [
            // Matching rules of the selected zone
            Column {
                width: parent ? parent.width : 316
                visible: root.vm.inspectorTab === 0 && root.vm.selectedZone && !!root.vm.selectedZone.zone_id
                spacing: 4
                Text {
                    text: qsTr("Rules for the selected zone")
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: 11
                    font.weight: Font.DemiBold
                }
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
                        Layout.fillWidth: true; height: 36; radius: Theme.rSm; color: Theme.bgSurface; border.width: 1; border.color: Theme.borderDefault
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
                        Layout.fillWidth: true; height: 36; radius: Theme.rSm; color: Theme.bgSurface; border.width: 1; border.color: Theme.borderDefault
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
                        Layout.fillWidth: true; height: 36; radius: Theme.rSm; color: Theme.bgSurface; border.width: 1; border.color: Theme.borderDefault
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
                        Layout.fillWidth: true; height: 36; radius: Theme.rSm; color: Theme.bgSurface; border.width: 1; border.color: Theme.borderDefault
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
            },

            // Auto-bind target for new zones; its lists also add and remove factors/levels
            Rectangle {
                visible: root.vm.inspectorTab === 0
                width: parent.width
                implicitHeight: targetCol.implicitHeight
                color: "transparent"

                Column {
                    id: targetCol
                    anchors.fill: parent
                    spacing: 4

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
                            id: bindFactorSelect
                            size: "sm"
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1
                            model: root.vm.factorOptions
                            currentIndex: root.optionIndexForValue(root.vm.factorOptions, root.vm.selectedFactorId)
                            placeholderText: qsTr("Factor")
                            manageable: true
                            busy: root.vm.designBusy
                            menuMinWidth: 230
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
                                designRemovalDialog.setOrigin(bindFactorSelect)
                                root.vm.removeFactor(root.vm.factorOptions[idx].value)
                            }
                        }
                        Select {
                            id: bindLevelSelect
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1
                            size: "sm"
                            enabled: root.vm.selectedFactorId !== ""
                            model: root.vm.levelOptions
                            currentIndex: root.optionIndexForValue(root.vm.levelOptions, root.vm.selectedLevelId)
                            placeholderText: qsTr("Level")
                            manageable: true
                            busy: root.vm.designBusy
                            menuAlign: "right"
                            menuMinWidth: 230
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
                                designRemovalDialog.setOrigin(bindLevelSelect)
                                root.vm.removeLevel(root.vm.selectedFactorId, root.vm.levelOptions[idx].value)
                            }
                        }
                    }
                }
            },

            // Manual frame: the interval being added
            Column {
                width: parent ? parent.width : 316
                visible: root.vm.inspectorTab === 1
                spacing: wb.controlSpacing

                RowLayout {
                    id: manualFrameRange
                    width: parent.width
                    spacing: Theme.sp2
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: wb.controlLabelGap
                        Text { text: qsTr("START FRAME"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 11; font.weight: Font.DemiBold }
                        FrameField {
                            width: parent.width
                            size: "sm"
                            from: 0
                            to: Math.max(0, root.vm.totalFrames - 1)
                            currentFrame: root.vm.totalFrames > 0 ? root.vm.currentFrame : -1
                            value: root.vm.startFrame
                            onValueModified: (v) => root.vm.setStartFrame(v)
                        }
                    }
                    Column {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: wb.controlLabelGap
                        Text { text: qsTr("END FRAME"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 11; font.weight: Font.DemiBold }
                        FrameField {
                            width: parent.width
                            size: "sm"
                            from: 0
                            to: Math.max(0, root.vm.totalFrames - 1)
                            currentFrame: root.vm.totalFrames > 0 ? root.vm.currentFrame : -1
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
                        spacing: wb.controlLabelGap
                        Text { text: qsTr("Factor"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        Select {
                            id: manualFactorSelect
                            width: parent.width
                            size: "sm"
                            model: root.vm.factorOptions
                            currentIndex: root.optionIndexForValue(root.vm.factorOptions, root.vm.selectedFactorId)
                            placeholderText: qsTr("Factor")
                            manageable: true
                            busy: root.vm.designBusy
                            menuMinWidth: 230
                            addLabel: qsTr("Add factor")
                            addPlaceholder: qsTr("Factor name, e.g. Road type")
                            removeTooltip: qsTr("Remove factor")
                            onAddRequested: (name) => root.vm.addFactor(name, "draft")
                            onRemoveRequested: (idx) => {
                                designRemovalDialog.setOrigin(manualFactorSelect)
                                root.vm.removeFactor(root.vm.factorOptions[idx].value)
                            }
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
                        spacing: wb.controlLabelGap
                        Text { text: qsTr("Level"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        Select {
                            id: manualLevelSelect
                            width: parent.width
                            size: "sm"
                            enabled: root.vm.selectedFactorId !== ""
                            model: root.vm.levelOptions
                            currentIndex: root.optionIndexForValue(root.vm.levelOptions, root.vm.selectedLevelId)
                            placeholderText: qsTr("Level")
                            manageable: true
                            busy: root.vm.designBusy
                            menuAlign: "right"
                            menuMinWidth: 230
                            addLabel: qsTr("Add level")
                            addPlaceholder: qsTr("Level name, e.g. Highway")
                            removeTooltip: qsTr("Remove level")
                            onAddRequested: (name) => root.vm.addLevel(root.vm.selectedFactorId, name, "draft")
                            onRemoveRequested: (idx) => {
                                designRemovalDialog.setOrigin(manualLevelSelect)
                                root.vm.removeLevel(root.vm.selectedFactorId, root.vm.levelOptions[idx].value)
                            }
                            onActivated: (idx) => {
                                const opts = root.vm.levelOptions
                                if (idx >= 0 && idx < opts.length)
                                    root.vm.selectLevel(opts[idx].value)
                            }
                        }
                    }
                }
            }
        ]

        inspectorFooter: Column {
            y: Theme.sp2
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
    GuideTarget { key: "gpsEpoch.design"; target: geofenceColumn }
    GuideTarget { key: "gpsEpoch.map"; target: mapFrame }
    GuideTarget { key: "gpsEpoch.tools"; target: toolStrip }
    GuideTarget { key: "gpsEpoch.pip"; target: pipChip }
    GuideTarget { key: "gpsEpoch.zones"; target: zoneListHeader }
    GuideTarget { key: "gpsEpoch.recordList"; target: recordList }
    GuideTarget { key: "gpsEpoch.compute"; target: computeButton }
    GuideTarget { key: "gpsEpoch.manual"; target: inspectorModeSwitch }

    // A factor or level that saved work uses: list what its removal releases.
    DesignRemovalDialog {
        id: designRemovalDialog
        prompt: root.vm.removalPrompt
        onConfirmed: root.vm.confirmDesignRemoval()
        onCancelled: root.vm.cancelDesignRemoval()
    }
}

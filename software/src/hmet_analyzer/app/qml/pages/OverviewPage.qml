import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components
import "templates"

// Project Overview page (Q5.10, T2 DashboardPage, merged with Analysis Summary D7).
Item {
    id: root

    required property var vm

    DashboardPage {
        anchors.fill: parent
        title: root.vm.projectName
        subtitle: root.vm.projectSubtitle

        headerActions: [
            Button {
                id: manageDataButton
                text: qsTr("Manage data…")
                icon: "folder"
                variant: "secondary"
                size: "sm"
                enabled: root.vm.managerRecordings.length > 0
                onClicked: root.vm.openDataManager("")
            },
            Button {
                id: continueButton
                text: qsTr("Continue: Analysis →")
                // Moving to another page is navigation, not the page's own action: secondary.
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.continueAnalysis()
            }
        ]

        // KPI row (4 cards)
        RowLayout {
            id: kpiRow
            width: parent.width
            spacing: Theme.sp4

            KpiCard {
                Layout.fillWidth: true
                label: qsTr("Recordings")
                value: String(root.vm.recordingCount)
                icon: "film"
            }
            KpiCard {
                Layout.fillWidth: true
                label: qsTr("Events ready")
                value: root.vm.eventsReadyCount + " / " + root.vm.recordingCount
                icon: "pulse"
                iconTone: "primary"
            }
            KpiCard {
                Layout.fillWidth: true
                label: qsTr("AOI mapped")
                value: root.vm.aoiMappedCount + " / " + root.vm.recordingCount
                icon: "target"
                iconTone: "primary"
            }
            KpiCard {
                Layout.fillWidth: true
                label: qsTr("Epochs labelled")
                value: root.vm.epochsLabelledCount + " / " + root.vm.recordingCount
                icon: "flag"
                iconTone: "primary"
            }
        }

        // Pipeline matrix with the four stream columns, full width (U2, layout A).
        Card {
            id: pipelineCard
            width: parent.width
            Column {
                width: parent.width
                spacing: Theme.sp2
                RowLayout {
                    width: parent.width
                    Text { Layout.fillWidth: true; text: qsTr("Pipeline by recording"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsSection; font.weight: Font.DemiBold }
                    Button {
                        id: bindExtraButton
                        text: qsTr("Bind extra data…")
                        icon: "link"
                        variant: "secondary"
                        size: "sm"
                        visible: root.binding !== null
                        enabled: root.vm.managerRecordings.length > 0
                        onClicked: root.binding.openBatch()
                    }
                }
                Table {
                    id: pipelineTable
                    width: parent.width
                    height: headerHeight + Math.max(3, Math.min(8, root.vm.recordingStreams.length)) * rowHeight + _footerHeight
                    model: root.vm.pipelineTableModel
                    columnWidths: [200, 76, 92, 84, 84, 150, 140, 150, 150]
                    customColumns: root.binding !== null ? [5, 6, 7, 8] : []
                    cellComponent: streamCell
                    // Table rows follow the same recording order as managerRecordings.
                    onRowClicked: (row) => {
                        const item = root.vm.managerRecordings[row]
                        if (item) root.vm.openDataManager(item.recordingId)
                    }
                }
                Flow {
                    width: parent.width
                    spacing: Theme.sp4
                    visible: root.binding !== null
                    Repeater {
                        model: [
                            { icon: "check", tone: Theme.success, text: qsTr("From the device") },
                            { icon: "link", tone: Theme.primary, text: qsTr("Bound by hand") },
                            { icon: "", tone: Theme.textMuted, text: qsTr("— None") },
                            { icon: "alert", tone: Theme.danger, text: qsTr("File missing or changed") },
                            { icon: "", dot: true, tone: Theme.warning, text: qsTr("● Results made from older data").replace(/^●\s*/, "") }
                        ]
                        delegate: Row {
                            required property var modelData
                            spacing: 4
                            Icon { visible: modelData.icon !== ""; anchors.verticalCenter: parent.verticalCenter; name: modelData.icon; size: 13; color: modelData.tone }
                            Rectangle { visible: modelData.dot === true; anchors.verticalCenter: parent.verticalCenter; width: 7; height: 7; radius: 3.5; color: modelData.tone }
                            Text { text: modelData.text; color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        }
                    }
                    Text { text: qsTr("Click a cell to bind, change or unbind. Gaze data and the scene video cannot be changed."); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                }
            }
        }

        Card {
            width: parent.width
            Column {
                width: parent.width
                spacing: Theme.sp2
                Text { text: qsTr("Project"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsSection; font.weight: Font.DemiBold }
                RowLayout { width: parent.width; Text { Layout.preferredWidth: 96; text: qsTr("Device"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption } Text { Layout.fillWidth: true; text: root.vm.deviceName; elide: Text.ElideRight; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel } }
                RowLayout { width: parent.width; Text { Layout.preferredWidth: 96; text: qsTr("Data source"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption } Text { Layout.fillWidth: true; text: root.vm.sourcePath; elide: Text.ElideMiddle; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel } }
                RowLayout { width: parent.width; Text { Layout.preferredWidth: 96; text: qsTr("Analysis folder"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption } Text { Layout.fillWidth: true; text: root.vm.analysisPath; elide: Text.ElideMiddle; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel } }
                RowLayout { visible: root.vm.description !== ""; width: parent.width; Text { Layout.preferredWidth: 96; text: qsTr("Description"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption } Text { Layout.fillWidth: true; text: root.vm.description; elide: Text.ElideRight; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel } }
            }
        }

        // Bottom row: Gaze data quality + Recent activity
        RowLayout {
            width: parent.width
            spacing: Theme.sp4

            Card {
                id: qualityCard
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.alignment: Qt.AlignTop
                Column {
                    width: parent.width
                    spacing: Theme.sp2
                    RowLayout {
                        width: parent.width
                        Text { Layout.fillWidth: true; text: qsTr("Gaze data quality"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsSection; font.weight: Font.DemiBold }
                        Text { text: qsTr("Average valid samples") + "  " + root.vm.qualityAverageText; color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                    }
                    // Legend: colour is not the only cue; the tick on every bar marks the threshold.
                    Text {
                        visible: root.vm.qualityRows.length > 0
                        width: parent.width
                        wrapMode: Text.WordWrap
                        text: qsTr("The tick marks %1% valid samples. Bars below it are amber (%2% or more) or red.").arg(Math.round(root.vm.qualityGoodPercent)).arg(Math.round(root.vm.qualityFairPercent))
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                    Text {
                        visible: root.vm.qualityRows.length === 0
                        text: qsTr("No gaze data yet")
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                    }
                    ListView {
                        id: qualityList
                        visible: count > 0
                        width: parent.width
                        height: Math.min(contentHeight, 132)
                        clip: true
                        spacing: 2
                        boundsBehavior: Flickable.StopAtBounds
                        model: root.vm.qualityRows
                        delegate: Item {
                            id: qualityRow
                            required property var modelData
                            readonly property color toneColor: modelData.tone === "success" ? Theme.success
                                : modelData.tone === "warning" ? Theme.warning
                                : modelData.tone === "danger" ? Theme.danger
                                : Theme.textMuted
                            width: qualityList.width
                            height: 24

                            Text {
                                id: qualityName
                                width: Math.min(190, parent.width * 0.42)
                                anchors.verticalCenter: parent.verticalCenter
                                text: qualityRow.modelData.name
                                elide: Text.ElideMiddle
                                color: Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                            }
                            Rectangle {
                                id: qualityTrack
                                anchors.left: qualityName.right
                                anchors.leftMargin: Theme.sp2
                                anchors.right: qualityValue.left
                                anchors.rightMargin: Theme.sp2
                                anchors.verticalCenter: parent.verticalCenter
                                height: 6
                                radius: height / 2
                                color: Theme.bgSubtle
                                Rectangle {
                                    width: parent.width * Math.max(0, qualityRow.modelData.percent) / 100
                                    height: parent.height
                                    radius: parent.radius
                                    color: qualityRow.toneColor
                                }
                                // Threshold tick (good quality).
                                Rectangle {
                                    x: Math.round(parent.width * root.vm.qualityGoodPercent / 100)
                                    y: -3
                                    width: 1
                                    height: parent.height + 6
                                    color: Theme.textSecondary
                                }
                            }
                            Text {
                                id: qualityValue
                                width: 48
                                anchors.right: parent.right
                                anchors.verticalCenter: parent.verticalCenter
                                horizontalAlignment: Text.AlignRight
                                text: qualityRow.modelData.text
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                                font.weight: Font.DemiBold
                                font.features: { "tnum": 1 }
                            }
                        }
                    }
                }
            }

            Card {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.alignment: Qt.AlignTop
                Column {
                    width: parent.width
                    spacing: Theme.sp2
                    Text { text: qsTr("Recent activity"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsSection; font.weight: Font.DemiBold }
                    Text {
                        visible: root.vm.recentActivity.length === 0
                        text: qsTr("No recent tasks recorded")
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                    }
                    Repeater {
                        model: root.vm.recentActivity
                        delegate: RowLayout {
                            required property var modelData
                            width: parent.width
                            StatusDot { status: modelData.status || "done" }
                            Text { Layout.fillWidth: true; text: modelData.title; elide: Text.ElideRight; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel }
                            Text { text: modelData.detail || ""; color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        }
                    }
                }
            }
        }
    }

    // Onboarding tour anchors (app/viewmodels/guide/overview.py).
    GuideTarget { key: "overview.kpis"; target: kpiRow }
    GuideTarget { key: "overview.pipeline"; target: pipelineCard }
    GuideTarget { key: "overview.quality"; target: qualityCard }
    GuideTarget { key: "overview.continue"; target: continueButton }
    // Data management panel tour (viewmodels/guide/data_manager.py); "dataManager.delete" sits in the tree.
    GuideTarget { key: "dataManager.recording"; target: recordingSelect }
    GuideTarget { key: "dataManager.tree"; target: lineageTree }

    // Recording switch: one Select row per recording, in the order of the pipeline table.
    // Stream binding (U2): null until the app wires the binding view model in.
    readonly property var binding: root.vm.streamBinding
    readonly property var _roleNames: ({
        gps: qsTr("GPS"), imu: qsTr("IMU"), markers: qsTr("External events"), external_video: qsTr("External video")
    })
    property var _menuCell: null      // { recordingId, name, role, status, fileName, stale, canUnbind }

    function streamCellData(row, column) {
        const rec = root.vm.recordingStreams[row]
        if (!rec) return null
        const index = column - root.vm.streamColumnOffset
        const roles = ["gps", "imu", "markers", "external_video"]
        const cell = rec.streams && rec.streams.length > index ? rec.streams[index] : null
        return {
            recordingId: rec.recordingId, name: rec.name, role: roles[index],
            status: cell ? cell.status : "missing", fileName: cell ? cell.fileName : "",
            stale: cell ? cell.stale : false, canUnbind: cell ? cell.canUnbind : false
        }
    }

    function statusText(status) {
        if (status === "native") return qsTr("From the device")
        if (status === "bound") return qsTr("Bound by hand")
        if (status === "detached") return qsTr("Unbound")
        if (status === "broken") return qsTr("File missing")
        return qsTr("None")
    }

    function openStreamCell(data, cellItem) {
        if (!root.binding || !data) return
        if (data.status === "missing" || data.status === "detached") {
            root.binding.openBind(data.recordingId, data.role)
            return
        }
        root._menuCell = data
        cellMenu.parent = cellItem
        cellMenu.open()
    }

    Component {
        id: streamCell
        Item {
            id: sc
            property int cellRow: -1
            property int cellColumn: -1
            property bool cellHovered: false
            readonly property var info: root.streamCellData(cellRow, cellColumn)
            readonly property string status: info ? info.status : "missing"
            readonly property bool empty: status === "missing" || status === "detached"

            Row {
                anchors.left: parent.left
                anchors.leftMargin: Theme.sp3
                anchors.right: parent.right
                anchors.rightMargin: Theme.sp2
                anchors.verticalCenter: parent.verticalCenter
                spacing: 6
                visible: !(sc.empty && (cellTap.hovered || sc.cellHovered && cellTap.hovered))

                Icon {
                    anchors.verticalCenter: parent.verticalCenter
                    visible: !sc.empty
                    size: 14
                    name: sc.status === "native" ? "check" : sc.status === "bound" ? "link" : "alert"
                    color: sc.status === "native" ? Theme.success : sc.status === "bound" ? Theme.primary : Theme.danger
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.min(implicitWidth, sc.width - Theme.sp3 - Theme.sp2 - 40)
                    elide: Text.ElideMiddle
                    text: sc.status === "missing" ? "—"
                        : sc.status === "detached" ? qsTr("Unbound")
                        : sc.status === "broken" ? qsTr("File missing")
                        : (sc.info && sc.info.fileName !== "" ? sc.info.fileName : root.statusText(sc.status))
                    color: sc.status === "broken" ? Theme.textPrimary : sc.empty ? Theme.textMuted : Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsTableCell
                    font.italic: sc.status === "detached"
                }
                Rectangle {
                    anchors.verticalCenter: parent.verticalCenter
                    visible: sc.info !== null && sc.info.stale
                    width: 7; height: 7; radius: 3.5
                    color: Theme.warning
                }
            }

            // Empty cells show a bind button while the pointer is on them.
            Rectangle {
                visible: sc.empty && cellTap.hovered
                anchors.left: parent.left
                anchors.leftMargin: Theme.sp2
                anchors.verticalCenter: parent.verticalCenter
                height: 24
                width: bindRow.implicitWidth + 16
                radius: Theme.rSm
                color: Theme.primarySubtle
                border.width: 1
                border.color: Theme.primary
                Row {
                    id: bindRow
                    anchors.centerIn: parent
                    spacing: 4
                    Icon { anchors.verticalCenter: parent.verticalCenter; name: "plus"; size: 12; color: Theme.primary }
                    Text { anchors.verticalCenter: parent.verticalCenter; text: qsTr("Bind"); color: Theme.primary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Theme.weightSemibold }
                }
            }

            HoverHandler { id: cellTap; cursorShape: Qt.PointingHandCursor }
            TapHandler { onTapped: root.openStreamCell(sc.info, sc) }

            Tooltip {
                target: sc
                shown: cellTap.hovered && sc.info !== null && (sc.info.stale || sc.status === "broken")
                text: sc.status === "broken"
                    ? qsTr("The bound file cannot be found or has changed since binding.")
                    : qsTr("Results made with the earlier %1 data are out of date.").arg(sc.info ? root._roleNames[sc.info.role] : "")
            }
        }
    }

    Popover {
        id: cellMenu
        width: 230
        align: "left"
        onClosed: root._menuCell = null
        Column {
            width: parent.width
            Column {
                width: parent.width
                topPadding: 6
                bottomPadding: 6
                leftPadding: 10
                rightPadding: 10
                spacing: 2
                Text {
                    width: parent.width - 20
                    elide: Text.ElideRight
                    text: root._menuCell ? root._roleNames[root._menuCell.role] + " · " + root._menuCell.name : ""
                    color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Theme.weightSemibold
                }
                Text {
                    width: parent.width - 20
                    elide: Text.ElideMiddle
                    text: root._menuCell ? (root._menuCell.fileName !== "" ? root._menuCell.fileName + " · " : "") + root.statusText(root._menuCell.status) : ""
                    color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption
                }
            }
            Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }
            Repeater {
                model: {
                    const cell = root._menuCell
                    if (!cell) return []
                    const items = [{ key: "change", text: qsTr("Change file…"), icon: "refresh", danger: false }]
                    if (cell.role !== "external_video")
                        items.push({ key: "batch", text: qsTr("Apply to other recordings…"), icon: "layers", danger: false })
                    if (cell.stale)
                        items.push({ key: "stale", text: qsTr("Clear the out-of-date mark"), icon: "check", danger: false })
                    if (cell.canUnbind)
                        items.push({ key: "unbind", text: qsTr("Unbind"), icon: "x", danger: true })
                    return items
                }
                delegate: Rectangle {
                    required property var modelData
                    width: parent.width
                    height: 32
                    radius: Theme.rSm
                    color: itemHover.hovered ? (modelData.danger ? Theme.dangerSubtle : Theme.bgHover) : "transparent"
                    HoverHandler { id: itemHover; cursorShape: Qt.PointingHandCursor }
                    TapHandler {
                        onTapped: {
                            const cell = root._menuCell
                            const anchorItem = cellMenu.parent
                            cellMenu.close()
                            if (!cell) return
                            if (modelData.key === "change") root.binding.openBind(cell.recordingId, cell.role)
                            else if (modelData.key === "batch") root.binding.openBatchFrom(cell.recordingId, cell.role)
                            else if (modelData.key === "stale") root.binding.dismissStale(cell.recordingId, cell.role)
                            else if (modelData.key === "unbind") {
                                unbindDialog.setOrigin(anchorItem)
                                root.binding.requestUnbind(cell.recordingId, cell.role)
                            }
                        }
                    }
                    Row {
                        x: 10
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 8
                        Icon { anchors.verticalCenter: parent.verticalCenter; name: modelData.icon; size: 14; color: modelData.danger ? Theme.danger : Theme.textSecondary }
                        Text { anchors.verticalCenter: parent.verticalCenter; text: modelData.text; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel }
                    }
                }
            }
        }
    }

    Connections {
        target: root.binding
        ignoreUnknownSignals: true
        function onUnbindOpenRequested() { unbindDialog.open() }
        function onUnbindCloseRequested() { unbindDialog.close() }
    }

    Dialog {
        id: unbindDialog
        objectName: "streamUnbindConfirm"
        readonly property var state: root.binding ? root.binding.unbind : ({})
        title: state.title || ""
        dialogWidth: 540
        onClosed: if (root.binding && state.open) root.binding.cancelUnbind()

        Text {
            width: parent.width
            wrapMode: Text.WordWrap
            text: unbindDialog.state.body || ""
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsBody
            lineHeight: Theme.lhNormal
        }
        InlineAlert {
            width: parent.width
            visible: (unbindDialog.state.dependentsText || "") !== ""
            tone: "warning"
            title: qsTr("These results will be marked out of date")
            text: unbindDialog.state.dependentsText || ""
        }
        Text {
            width: parent.width
            visible: unbindDialog.state.loading === true
            text: qsTr("Checking which results use this data…")
            color: Theme.textMuted
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
        }
        InlineAlert {
            width: parent.width
            visible: (unbindDialog.state.error || "") !== ""
            tone: "danger"
            text: unbindDialog.state.error || ""
        }
        footerContent: [
            Button {
                text: qsTr("Cancel")
                variant: "secondary"
                size: "sm"
                onClicked: unbindDialog.close()
            },
            Button {
                text: unbindDialog.state.busy ? qsTr("Unbinding…") : qsTr("Unbind")
                variant: "danger"
                size: "sm"
                enabled: unbindDialog.state.open === true && !unbindDialog.state.loading && !unbindDialog.state.busy
                onClicked: root.binding.confirmUnbind()
            }
        ]
    }

    StreamBindingDialog {
        binding: root.binding
    }

    StreamBatchDialog {
        binding: root.binding
    }

    readonly property var recordingItems: root.vm.managerRecordings.map(item => ({ text: item.label }))

    function recordingIndex(recordingId) {
        const items = root.vm.managerRecordings
        for (let i = 0; i < items.length; ++i) {
            if (items[i].recordingId === recordingId)
                return i
        }
        return -1
    }

    property string _selectedLineageNodeId: ""
    property string _pendingCascadeNodeId: ""
    property string _pendingCascadeTitle: ""
    property int _pendingCascadeChildCount: 0
    property string _pendingCascadeSizeText: ""

    // Keep the Select in step with the VM and sequentially fetch remaining source inventories for the lineage tree.
    Connections {
        target: root.vm
        function onManagerChanged() {
            recordingSelect.currentIndex = root.recordingIndex(root.vm.managedRecordingId)
            if (
                dataDrawer.visible
                && !root.vm.managerLoading
                && !root.vm.managerBusy
                && root.vm.managerHasPendingLineageSources
            ) {
                Qt.callLater(root.vm.loadNextLineageSource)
            }
        }
    }

    // Half-screen data management drawer with layered causal lineage tree.
    Drawer {
        id: dataDrawer
        objectName: "dataManagerDrawer"
        drawerWidth: Math.min(940, Math.max(680, Math.round(root.width * 0.74)))
        // Wide panel: slide in from the window's right edge rather than the 24 px nudge.
        slideDistance: drawerWidth + 16
        slideDuration: Theme.motion.emphasis
        fadeFrom: 1
        title: qsTr("Data management")
        visible: root.vm.dataManagerOpen
        onOpened: {
            if (
                !root.vm.managerLoading
                && !root.vm.managerBusy
                && root.vm.managerHasPendingLineageSources
            ) {
                Qt.callLater(root.vm.loadNextLineageSource)
            }
        }
        onClosed: {
            root._pendingCascadeNodeId = ""
            confirmCascadeDialog.close()
            confirmExcludeRecordingDialog.close()
            root.vm.closeDataManager()
        }
        footerContent: [
            Text {
                Layout.alignment: Qt.AlignVCenter
                text: qsTr("Original scene video and vendor native events are protected.")
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            },
            Button {
                text: qsTr("Close")
                variant: "secondary"
                size: "sm"
                onClicked: dataDrawer.close()
            }
        ]

        Column {
            id: topControlsCol
            width: parent.width
            spacing: Theme.sp3

            InlineAlert {
                width: parent.width
                visible: root.vm.managerError !== ""
                tone: "danger"
                text: root.vm.managerError
            }

            // Top recording selector + matching-height buttons (36 px = Select & Button md)
            RowLayout {
                width: parent.width
                spacing: Theme.sp2

                Text {
                    text: qsTr("Recording")
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Theme.weightSemibold
                }

                Select {
                    id: recordingSelect
                    Layout.fillWidth: true
                    model: root.recordingItems
                    onActivated: (index) => root.vm.selectManagedRecording(root.vm.managerRecordings[index].recordingId)
                }

                Button {
                    visible: root.vm.managerDraftCount > 0
                    text: root.vm.managerShowDrafts
                        ? qsTr("Hide drafts (%1)").arg(root.vm.managerDraftCount)
                        : qsTr("Show drafts (%1)").arg(root.vm.managerDraftCount)
                    variant: "secondary"
                    size: "md"
                    enabled: !root.vm.managerBusy
                    onClicked: root.vm.setManagerShowDrafts(!root.vm.managerShowDrafts)
                }

                Button {
                    id: excludeRecordingButton
                    text: qsTr("Exclude from project")
                    variant: "secondary"
                    size: "md"
                    enabled: root.vm.managerCanExcludeRecording
                    onClicked: confirmExcludeRecordingDialog.openFrom(excludeRecordingButton)
                }
            }

            RowLayout {
                width: parent.width
                spacing: Theme.sp2
                // Only a stage-page filter shows here; loading is shown inside the tree so the
                // tree never changes height while sources load.
                visible: root.vm.managerFilterText !== ""

                Text {
                    Layout.fillWidth: true
                    text: root.vm.managerFilterText
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
                Button {
                    visible: root.vm.managerFilterText !== ""
                    text: qsTr("Show all")
                    variant: "ghost"
                    size: "sm"
                    onClicked: root.vm.clearKindFilter()
                }
            }

            // Extra data of this recording: change or unbind here as on the overview table (U2, 4.3).
            Column {
                id: managerStreams
                objectName: "dataManagerStreams"
                width: parent.width
                spacing: Theme.sp2
                visible: root.binding !== null && root.vm.managedRecordingId !== ""
                readonly property var rec: {
                    const rows = root.vm.recordingStreams
                    for (let i = 0; i < rows.length; i++)
                        if (rows[i].recordingId === root.vm.managedRecordingId) return rows[i]
                    return null
                }

                Text {
                    text: qsTr("Extra data")
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Theme.weightSemibold
                }
                Row {
                    width: parent.width
                    spacing: Theme.sp2
                    Repeater {
                        model: ["gps", "imu", "markers", "external_video"]
                        delegate: Rectangle {
                            id: streamCard
                            required property var modelData
                            required property int index
                            readonly property var cell: {
                                const rec = managerStreams.rec
                                const found = rec && rec.streams ? rec.streams.find(item => item.role === modelData) : null
                                return found || { role: modelData, status: "missing", fileName: "", stale: false, canUnbind: false }
                            }
                            readonly property bool empty: cell.status === "missing" || cell.status === "detached"
                            width: (parent.width - 3 * Theme.sp2) / 4
                            height: cardCol.implicitHeight + 2 * Theme.sp2
                            radius: Theme.rSm
                            color: Theme.bgSurface
                            border.width: 1
                            border.color: cell.status === "broken" ? Theme.danger : Theme.borderDefault

                            Column {
                                id: cardCol
                                x: Theme.sp2
                                y: Theme.sp2
                                width: parent.width - 2 * Theme.sp2
                                spacing: 4
                                Row {
                                    width: parent.width
                                    spacing: 6
                                    Text {
                                        text: root._roleNames[streamCard.modelData]
                                        color: Theme.textPrimary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsLabel
                                        font.weight: Theme.weightSemibold
                                    }
                                    Text {
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: root.statusText(streamCard.cell.status)
                                        color: streamCard.cell.status === "broken" ? Theme.textPrimary : Theme.textMuted
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsCaption
                                    }
                                }
                                Row {
                                    width: parent.width
                                    spacing: 4
                                    Icon {
                                        anchors.verticalCenter: parent.verticalCenter
                                        visible: !streamCard.empty
                                        size: 13
                                        name: streamCard.cell.status === "native" ? "check" : streamCard.cell.status === "bound" ? "link" : "alert"
                                        color: streamCard.cell.status === "native" ? Theme.success : streamCard.cell.status === "bound" ? Theme.primary : Theme.danger
                                    }
                                    Text {
                                        width: parent.width - 20
                                        elide: Text.ElideMiddle
                                        text: streamCard.cell.fileName !== "" ? streamCard.cell.fileName : "—"
                                        color: streamCard.empty ? Theme.textMuted : Theme.textSecondary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsCaption
                                    }
                                }
                                Flow {
                                    width: parent.width
                                    spacing: 2
                                    Button {
                                        text: streamCard.empty ? qsTr("Bind…") : qsTr("Change…")
                                        variant: "ghost"
                                        size: "sm"
                                        onClicked: root.binding.openBind(root.vm.managedRecordingId, streamCard.modelData)
                                    }
                                    Button {
                                        visible: streamCard.cell.canUnbind
                                        text: qsTr("Unbind")
                                        variant: "ghost"
                                        size: "sm"
                                        onClicked: {
                                            unbindDialog.setOrigin(this)
                                            root.binding.requestUnbind(root.vm.managedRecordingId, streamCard.modelData)
                                        }
                                    }
                                    Button {
                                        visible: streamCard.cell.stale
                                        text: qsTr("Clear out-of-date mark")
                                        variant: "ghost"
                                        size: "sm"
                                        onClicked: root.binding.dismissStale(root.vm.managedRecordingId, streamCard.modelData)
                                    }
                                }
                            }
                            // Results made from the earlier file.
                            Rectangle {
                                visible: streamCard.cell.stale
                                anchors.top: parent.top
                                anchors.right: parent.right
                                anchors.margins: Theme.sp2
                                width: 7; height: 7; radius: 3.5
                                color: Theme.warning
                            }
                        }
                    }
                }
            }
        }

        DataLineageTree {
            id: lineageTree
            objectName: "dataLineageTree"
            width: parent.width
            height: Math.max(460, dataDrawer.height - topControlsCol.implicitHeight - 168)
            nodes: root.vm.managerLineageNodes
            edges: root.vm.managerLineageEdges
            selectedNodeId: root._selectedLineageNodeId
            cascadeNodeId: root._pendingCascadeNodeId
            busy: root.vm.managerBusy || root.vm.managerLoading
            loading: root.vm.managerLoading
            loadingText: qsTr("Loading processing lineage…")
            onNodeSelected: (nodeId) => root._selectedLineageNodeId = nodeId

            // Tour anchor: the first card's delete button (falls back to the tree when none).
            GuideTarget { key: "dataManager.delete"; target: lineageTree.firstDeleteControl }
            onLeafDeleteConfirmed: (nodeId) => root.vm.deleteLineageNode(nodeId)
            onCascadeDeleteRequested: (nodeId, title, descendantCount, totalSizeText) => {
                root._pendingCascadeNodeId = nodeId
                root._pendingCascadeTitle = title
                root._pendingCascadeChildCount = descendantCount
                root._pendingCascadeSizeText = totalSizeText
                // The dialog grows from the card's delete button.
                confirmCascadeDialog.openFrom(lineageTree.deleteControlFor(nodeId))
            }
        }
    }

    Dialog {
        id: confirmCascadeDialog
        objectName: "dataManagerConfirmCascade"
        title: qsTr("Remove “%1” and %2 downstream item(s)?")
            .arg(root._pendingCascadeTitle)
            .arg(root._pendingCascadeChildCount)
        dialogWidth: 480
        onClosed: root._pendingCascadeNodeId = ""
        onAccepted: {
            const target = root._pendingCascadeNodeId
            root._pendingCascadeNodeId = ""
            if (target !== "") {
                lineageTree.burstNode(target)
                root.vm.deleteLineageNode(target)
            }
        }

        Text {
            width: parent.width
            wrapMode: Text.WordWrap
            text: qsTr("This node and all downstream results along this branch will be moved to the project .trash folder. Upstream stages stay untouched so you can re-run from there anytime.")
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsBody
            lineHeight: Theme.lhNormal
        }
        Text {
            width: parent.width
            wrapMode: Text.WordWrap
            text: qsTr("Reclaimable branch size: about %1.").arg(root._pendingCascadeSizeText)
            color: Theme.textPrimary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Theme.weightSemibold
        }
        footerContent: [
            Button {
                text: qsTr("Cancel")
                variant: "secondary"
                size: "sm"
                onClicked: confirmCascadeDialog.close()
            },
            Button {
                text: qsTr("Move branch to trash")
                variant: "danger"
                size: "sm"
                enabled: root._pendingCascadeNodeId !== "" && !root.vm.managerBusy
                onClicked: confirmCascadeDialog.accept()
            }
        ]
    }

    Dialog {
        id: confirmExcludeRecordingDialog
        objectName: "dataManagerConfirmExcludeRecording"
        title: qsTr("Exclude “%1” from this project?").arg(root.vm.managedRecordingLabel)
        dialogWidth: 480
        onAccepted: root.vm.excludeManagedRecording()

        Text {
            width: parent.width
            wrapMode: Text.WordWrap
            text: qsTr("This removes the recording entry and its project-derived cache from the list (moved to project .trash). Your original video and gaze files on disk are never touched or deleted.")
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsBody
            lineHeight: Theme.lhNormal
        }
        footerContent: [
            Button {
                text: qsTr("Cancel")
                variant: "secondary"
                size: "sm"
                onClicked: confirmExcludeRecordingDialog.close()
            },
            Button {
                text: qsTr("Exclude recording")
                variant: "danger"
                size: "sm"
                enabled: root.vm.managerCanExcludeRecording
                onClicked: confirmExcludeRecordingDialog.accept()
            }
        ]
    }
}

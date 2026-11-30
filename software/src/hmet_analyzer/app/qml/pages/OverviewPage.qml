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
                variant: "primary"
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
                iconTone: "success"
            }
            KpiCard {
                Layout.fillWidth: true
                label: qsTr("Epochs labelled")
                value: root.vm.epochsLabelledCount + " / " + root.vm.recordingCount
                icon: "flag"
                iconTone: "warning"
            }
        }

        // Middle row: Pipeline matrix + Project info
        RowLayout {
            width: parent.width
            spacing: Theme.sp4

            Card {
                id: pipelineCard
                Layout.fillWidth: true
                Layout.preferredWidth: 2
                Layout.alignment: Qt.AlignTop
                Column {
                    width: parent.width
                    spacing: Theme.sp2
                    Text { text: qsTr("Pipeline by recording"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsSection; font.weight: Font.DemiBold }
                    Table {
                        width: parent.width
                        height: 200
                        model: root.vm.pipelineTableModel
                        columnWidths: [220, 110, 120, 90]
                        // Table rows follow the same recording order as managerRecordings.
                        onRowClicked: (row) => {
                            const item = root.vm.managerRecordings[row]
                            if (item) root.vm.openDataManager(item.recordingId)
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
                    Text { text: qsTr("Project"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsSection; font.weight: Font.DemiBold }
                    RowLayout { width: parent.width; Text { Layout.preferredWidth: 96; text: qsTr("Device"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption } Text { Layout.fillWidth: true; text: root.vm.deviceName; elide: Text.ElideRight; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel } }
                    RowLayout { width: parent.width; Text { Layout.preferredWidth: 96; text: qsTr("Data source"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption } Text { Layout.fillWidth: true; text: root.vm.sourcePath; elide: Text.ElideMiddle; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel } }
                    RowLayout { width: parent.width; Text { Layout.preferredWidth: 96; text: qsTr("Analysis folder"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption } Text { Layout.fillWidth: true; text: root.vm.analysisPath; elide: Text.ElideMiddle; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel } }
                    RowLayout { visible: root.vm.description !== ""; width: parent.width; Text { Layout.preferredWidth: 96; text: qsTr("Description"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption } Text { Layout.fillWidth: true; text: root.vm.description; elide: Text.ElideRight; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel } }
                }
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
                                radius: 3
                                color: Theme.bgSubtle
                                Rectangle {
                                    width: parent.width * Math.max(0, qualityRow.modelData.percent) / 100
                                    height: parent.height
                                    radius: parent.radius
                                    color: qualityRow.toneColor
                                }
                            }
                            Text {
                                id: qualityValue
                                width: 48
                                anchors.right: parent.right
                                anchors.verticalCenter: parent.verticalCenter
                                horizontalAlignment: Text.AlignRight
                                text: qualityRow.modelData.text
                                color: qualityRow.toneColor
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
                    text: qsTr("Exclude from project")
                    variant: "secondary"
                    size: "md"
                    enabled: root.vm.managerCanExcludeRecording
                    onClicked: confirmExcludeRecordingDialog.open()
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
                confirmCascadeDialog.open()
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

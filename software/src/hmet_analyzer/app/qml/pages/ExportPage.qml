import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components

// Export view (Q5.9) embedded as step 3 of StatisticsPage or standalone.
Item {
    id: root

    required property var vm
    // Frame target for the StatisticsPage guard (export_no_dataset).
    property alias previewArea: previewPanel
    implicitWidth: 960
    implicitHeight: 560

    function exportColumnWidths() {
        const cols = root.vm ? (root.vm.previewColumns || []) : []
        const fixed = {
            "SUBJECT": 106,
            "CODE": 92,
            "EPOCH_ID": 118,
            "RECORDING": 168,
            "CONDITION": 156,
            "AOI": 132
        }
        const widths = []
        for (let i = 0; i < cols.length; ++i) {
            const name = String(cols[i] || "").toUpperCase()
            if (fixed[name] !== undefined)
                widths.push(fixed[name])
            else
                widths.push(Math.max(122, Math.min(188, name.length * 9 + 46)))
        }
        return widths
    }

    function outputFilesLabel() {
        const exts = ["csv", "xlsx", "jsonl"]
        const idx = Math.max(0, Math.min(2, root.vm ? root.vm.exportFormatIndex : 0))
        const mainFile = "dataset." + exts[idx]
        return (root.vm && root.vm.includeProvenance) ? (mainFile + " + provenance.json") : mainFile
    }

    function formatBadgeLabel() {
        const layout = (root.vm && root.vm.exportLayoutIndex === 1) ? qsTr("Wide") : qsTr("Long")
        const fmts = ["CSV", "Excel", "JSONL"]
        const idx = Math.max(0, Math.min(2, root.vm ? root.vm.exportFormatIndex : 0))
        return layout + " · " + fmts[idx]
    }

    RowLayout {
        anchors.fill: parent
        spacing: Theme.sp4

        // Left: Full-height Export settings + Export bundle summary
        Rectangle {
            Layout.preferredWidth: 360
            Layout.minimumWidth: 330
            Layout.fillHeight: true
            color: Theme.bgSurface
            radius: Theme.rLg
            border.width: 1
            border.color: Theme.borderDefault

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 16
                spacing: Theme.sp3

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp2
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("Export settings")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                    Badge {
                        text: root.vm.previewRows.length > 0 ? qsTr("Ready") : qsTr("Preview needed")
                        tone: root.vm.previewRows.length > 0 ? "success" : "neutral"
                    }
                }

                Column {
                    id: targetField
                    Layout.fillWidth: true
                    spacing: 4
                    Text { text: qsTr("Target"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                    Segmented {
                        width: parent.width
                        model: [qsTr("Statistics software"), qsTr("Report figures")]
                        currentIndex: root.vm.exportTargetIndex
                        onActivated: (idx) => root.vm.setExportTargetIndex(idx)
                    }
                }

                Column {
                    id: layoutField
                    Layout.fillWidth: true
                    spacing: 4
                    Text { text: qsTr("Layout"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                    Select {
                        width: parent.width
                        model: [qsTr("Long format (one row per AOI)"), qsTr("Wide format")]
                        currentIndex: root.vm.exportLayoutIndex
                        onActivated: (idx) => root.vm.setExportLayoutIndex(idx)
                    }
                }

                Column {
                    id: formatField
                    Layout.fillWidth: true
                    spacing: 4
                    Text { text: qsTr("File format"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                    Row {
                        spacing: Theme.sp2
                        Chip { text: "CSV"; checked: root.vm.exportFormatIndex === 0; onToggled: root.vm.setExportFormatIndex(0) }
                        Chip { text: "Excel"; checked: root.vm.exportFormatIndex === 1; onToggled: root.vm.setExportFormatIndex(1) }
                        Chip { text: "JSONL"; checked: root.vm.exportFormatIndex === 2; onToggled: root.vm.setExportFormatIndex(2) }
                    }
                }

                Column {
                    id: locationField
                    Layout.fillWidth: true
                    spacing: 4
                    Text { text: qsTr("Save location"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                    Input {
                        width: parent.width
                        text: root.vm.exportLocation
                        placeholderText: qsTr("Select export directory…")
                        onTextChanged: root.vm.setExportLocation(text)
                    }
                }

                RowLayout {
                    id: provenanceRow
                    Layout.fillWidth: true
                    Column {
                        Layout.fillWidth: true
                        Text { text: qsTr("Include provenance file"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Font.Medium }
                        Text { text: qsTr("Source versions, algorithm & mapping run"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                    }
                    Switch {
                        checked: root.vm.includeProvenance
                        onToggled: (v) => root.vm.setIncludeProvenance(v)
                    }
                }

                // Bundle Summary Panel
                Rectangle {
                    id: bundleSummary
                    Layout.fillWidth: true
                    implicitHeight: bundleGrid.implicitHeight + 20
                    radius: Theme.rMd
                    color: Theme.bgSubtle
                    border.width: 1
                    border.color: Theme.borderDefault

                    GridLayout {
                        id: bundleGrid
                        anchors.fill: parent
                        anchors.margins: 10
                        columns: 2
                        columnSpacing: Theme.sp3
                        rowSpacing: 6

                        Column {
                            Layout.fillWidth: true
                            spacing: 1
                            Text { text: qsTr("Recordings"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro }
                            Text {
                                text: qsTr("%1 included").arg(root.vm.includedSourceCount)
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsControl
                                font.weight: Theme.weightSemibold
                            }
                        }
                        Column {
                            Layout.fillWidth: true
                            spacing: 1
                            Text { text: qsTr("Metrics"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro }
                            Text {
                                text: qsTr("%1 selected").arg(root.vm.selectedMetricCount)
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsControl
                                font.weight: Theme.weightSemibold
                            }
                        }
                        Column {
                            Layout.fillWidth: true
                            spacing: 1
                            Text { text: qsTr("Dataset size"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro }
                            Text {
                                text: qsTr("%1 × %2").arg(root.vm.previewRows.length).arg(root.vm.previewColumns.length)
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsControl
                                font.weight: Theme.weightSemibold
                            }
                        }
                        Column {
                            Layout.fillWidth: true
                            spacing: 1
                            Text { text: qsTr("Outputs"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro }
                            Text {
                                width: parent.width
                                elide: Text.ElideRight
                                text: root.outputFilesLabel()
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsControl
                                font.weight: Theme.weightSemibold
                            }
                        }
                    }
                }

                Item { Layout.fillHeight: true }

                Button {
                    id: exportButton
                    Layout.fillWidth: true
                    text: qsTr("Export analysis dataset")
                    variant: "primary"
                    blocked: root.vm.exportBlocked
                    onClicked: root.vm.exportDataset()
                }
            }
        }

        // Right: Full-height stacked Export Preview + Distribution & Descriptive Stats
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: Theme.sp4

            // Top: Export preview table (horizontal scrollbar + full width)
            Rectangle {
                id: previewPanel
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.preferredHeight: 54
                Layout.minimumHeight: 240
                color: Theme.bgSurface
                radius: Theme.rLg
                border.width: 1
                border.color: Theme.borderDefault

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 16
                    spacing: Theme.sp3

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Theme.sp2

                        Text {
                            Layout.fillWidth: true
                            text: qsTr("Export preview")
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsSection
                            font.weight: Font.DemiBold
                        }
                        Badge {
                            text: qsTr("%1 rows · %2 cols")
                                  .arg(root.vm.previewRows.length)
                                  .arg(root.vm.previewColumns.length)
                            tone: root.vm.previewRows.length > 0 ? "info" : "neutral"
                        }
                        Badge {
                            text: root.formatBadgeLabel()
                            tone: "neutral"
                        }
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        radius: Theme.rMd
                        color: Theme.bgSurface
                        border.width: 1
                        border.color: Theme.borderDefault
                        clip: true

                        Table {
                            id: exportTable
                            anchors.fill: parent
                            model: root.vm.previewTableModel
                            columnWidths: root.exportColumnWidths()
                            onSortRequested: (col) => root.vm.previewTableModel.sort(col, exportTable.sortOrder)
                        }
                        PanelLoadingOverlay {
                            objectName: "exportLoadingOverlay"
                            active: root.vm.busy
                            text: root.vm.validationMessage
                        }
                    }
                }
            }

            // Bottom: Real Distribution Chart + Descriptive KPI Strip
            Rectangle {
                id: distributionPanel
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.preferredHeight: 46
                Layout.minimumHeight: 230
                color: Theme.bgSurface
                radius: Theme.rLg
                border.width: 1
                border.color: Theme.borderDefault

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 16
                    spacing: Theme.sp3

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Theme.sp2

                        Text {
                            text: qsTr("Distribution")
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsSection
                            font.weight: Font.DemiBold
                        }
                        Badge {
                            visible: !!root.vm.distributionStats.hasData && root.vm.distributionStats.modeLabel !== ""
                            text: root.vm.distributionStats.modeLabel || ""
                            tone: "info"
                        }

                        Item { Layout.fillWidth: true }

                        Select {
                            visible: root.vm.distributionMetricOptions.length > 0
                            width: 210
                            model: root.vm.distributionMetricOptions
                            currentIndex: root.vm.distributionMetricIndex
                            placeholderText: qsTr("Metric column")
                            onActivated: (idx) => root.vm.setDistributionMetricIndex(idx)
                        }
                    }

                    // Descriptive Statistics KPI Strip
                    RowLayout {
                        visible: !!root.vm.distributionStats.hasData
                        Layout.fillWidth: true
                        spacing: Theme.sp2

                        Repeater {
                            model: [
                                { label: qsTr("Samples (N)"), val: String(root.vm.distributionStats.n || 0) },
                                { label: qsTr("Mean"), val: root.vm.distributionStats.mean || "—" },
                                { label: qsTr("SD"), val: root.vm.distributionStats.sd || "—" },
                                { label: qsTr("Range"), val: root.vm.distributionStats.rangeText || "—" }
                            ]
                            delegate: Rectangle {
                                required property var modelData
                                Layout.fillWidth: true
                                Layout.preferredWidth: 1
                                implicitHeight: 44
                                radius: Theme.rMd
                                color: Theme.bgSubtle
                                border.width: 1
                                border.color: Theme.borderDefault

                                RowLayout {
                                    anchors.fill: parent
                                    anchors.leftMargin: 12
                                    anchors.rightMargin: 12
                                    spacing: Theme.sp2
                                    Text {
                                        text: modelData.label
                                        color: Theme.textMuted
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsMicro
                                    }
                                    Item { Layout.fillWidth: true }
                                    Text {
                                        text: modelData.val
                                        color: Theme.textPrimary
                                        font.family: Theme.fontDisplay
                                        font.pixelSize: Theme.fsControl
                                        font.weight: Theme.weightSemibold
                                        font.features: { "tnum": 1 }
                                    }
                                }
                            }
                        }
                    }

                    // Bar Chart Canvas / Empty Placeholder
                    Rectangle {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        radius: Theme.rMd
                        color: Theme.bgSubtle
                        border.width: 1
                        border.color: Theme.borderDefault
                        clip: true

                        // Populated grouped/histogram bars
                        RowLayout {
                            visible: root.vm.distributionItems.length > 0
                            anchors.fill: parent
                            anchors.leftMargin: 16
                            anchors.rightMargin: 16
                            anchors.topMargin: 12
                            anchors.bottomMargin: 10
                            spacing: Theme.sp3

                            Repeater {
                                model: root.vm.distributionItems
                                delegate: ColumnLayout {
                                    id: barCol
                                    required property var modelData
                                    Layout.fillWidth: true
                                    Layout.preferredWidth: 1
                                    Layout.fillHeight: true
                                    spacing: 4

                                    property bool hovered: false

                                    Text {
                                        Layout.alignment: Qt.AlignHCenter
                                        text: barCol.modelData.formattedValue || ""
                                        color: barCol.hovered ? Theme.primary : Theme.textSecondary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: 11
                                        font.weight: Font.DemiBold
                                        font.features: { "tnum": 1 }
                                    }

                                    Item {
                                        Layout.fillWidth: true
                                        Layout.fillHeight: true

                                        // Baseline guide
                                        Rectangle {
                                            anchors.left: parent.left
                                            anchors.right: parent.right
                                            anchors.bottom: parent.bottom
                                            height: 1
                                            color: Theme.borderDefault
                                        }

                                        Rectangle {
                                            anchors.horizontalCenter: parent.horizontalCenter
                                            anchors.bottom: parent.bottom
                                            width: Math.min(54, Math.max(18, parent.width * 0.56))
                                            height: Math.max(6, Math.round((parent.height - 4) * Math.max(0.05, Math.min(1.0, Number(barCol.modelData.ratio || 0)))))
                                            radius: Theme.rXs
                                            color: barCol.hovered ? Theme.primaryHover : Theme.primary
                                            opacity: barCol.hovered ? 1.0 : 0.85

                                            Behavior on height { NumberAnimation { duration: Theme.motion.fast } }
                                            Behavior on color { ColorAnimation { duration: Theme.motion.fast } }
                                        }

                                        HoverHandler {
                                            onHoveredChanged: barCol.hovered = hovered
                                        }
                                    }

                                    Text {
                                        Layout.fillWidth: true
                                        horizontalAlignment: Text.AlignHCenter
                                        elide: Text.ElideRight
                                        text: barCol.modelData.label || ""
                                        color: Theme.textPrimary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsMicro
                                        font.weight: Theme.weightMedium
                                    }

                                    Text {
                                        Layout.fillWidth: true
                                        horizontalAlignment: Text.AlignHCenter
                                        text: qsTr("n=%1").arg(barCol.modelData.count || 0)
                                        color: Theme.textMuted
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsMicro
                                        font.features: { "tnum": 1 }
                                    }
                                }
                            }
                        }

                        // Empty state when no numeric preview rows exist
                        Column {
                            visible: root.vm.distributionItems.length === 0
                            anchors.centerIn: parent
                            width: Math.min(parent.width - 32, 420)
                            spacing: Theme.sp2

                            Text {
                                width: parent.width
                                horizontalAlignment: Text.AlignHCenter
                                wrapMode: Text.WordWrap
                                text: qsTr("No numeric distribution data yet — generate a dataset preview to inspect group means and descriptive stats.")
                                color: Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                            }

                            Button {
                                anchors.horizontalCenter: parent.horizontalCenter
                                text: qsTr("Generate preview")
                                variant: "secondary"
                                size: "sm"
                                blocked: root.vm.previewBlocked
                                onClicked: root.vm.generatePreview()
                            }
                        }
                    }
                }
            }
        }
    }

    GuideTarget { key: "export.target"; target: targetField }
    GuideTarget { key: "export.layout"; target: layoutField }
    GuideTarget { key: "export.format"; target: formatField }
    GuideTarget { key: "export.location"; target: locationField }
    GuideTarget { key: "export.bundle"; target: bundleSummary }
    GuideTarget { key: "export.preview"; target: previewPanel }
    GuideTarget { key: "export.distribution"; target: distributionPanel }
    GuideTarget { key: "export.provenance"; target: provenanceRow }
    GuideTarget { key: "export.run"; target: exportButton }
}

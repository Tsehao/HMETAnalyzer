import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components
import "templates"

// Statistics page (Q5.8 + Q5.9 Export on step 3, T2 DashboardPage).
// Steps:
//   0 · Data sources         -> All project recordings with per-stage checkmarks & blocking reasons
//   1 · Conditions & metrics -> Condition summary, preset & Metric library
//   2 · Dataset              -> Dataset preview & materialization
//   3 · Export               -> ExportPage
Item {
    id: root

    required property var vm

    // Status pills: white fill, colour only on the border and text (no tinted fill).
    // Cool sage for ready, cool wine for missing, muted amber for partial.
    readonly property color okFg: "#2F6B5C"
    readonly property color okBorder: "#A9CBBF"
    readonly property color warnFg: "#8A5A12"
    readonly property color warnBorder: "#E3CC9C"
    readonly property color errFg: "#9A3F51"
    readonly property color errBorder: "#DDB7C0"

    function stageBg(state) {
        if (state === "pending") return Theme.bgSubtle
        return Theme.bgSurface
    }

    function stageBorder(state) {
        if (state === "ok") return root.okBorder
        if (state === "warn") return root.warnBorder
        if (state === "pending") return Theme.borderDefault
        return root.errBorder
    }

    function stageFg(state) {
        if (state === "ok") return root.okFg
        if (state === "warn") return root.warnFg
        if (state === "pending") return Theme.textMuted
        return root.errFg
    }

    function stageGlyph(state) {
        if (state === "ok") return "✓ "
        if (state === "warn") return "⚠ "
        if (state === "pending") return "… "
        return "✕ "
    }

    function optionIndex(opts, val) {
        if (!opts) return -1
        for (let i = 0; i < opts.length; ++i) {
            if (String(opts[i].value || "") === String(val || ""))
                return i
        }
        return -1
    }

    property string activeMetricCategory: "All"

    readonly property string effectiveMetricCategory: {
        const cats = root.vm ? (root.vm.metricCategories || []) : []
        for (let i = 0; i < cats.length; ++i) {
            if (String(cats[i].name || "") === root.activeMetricCategory)
                return root.activeMetricCategory
        }
        return "All"
    }

    function filteredMetrics() {
        const all = root.vm ? (root.vm.metricCatalog || []) : []
        const cat = root.effectiveMetricCategory
        if (!cat || cat === "All")
            return all
        const out = []
        for (let i = 0; i < all.length; ++i) {
            if (String(all[i].group || "") === cat)
                out.push(all[i])
        }
        return out
    }

    function totalConditionLevels() {
        const conds = root.vm ? (root.vm.conditionSummary || []) : []
        let total = 0
        for (let i = 0; i < conds.length; ++i) {
            const c = conds[i]
            if (c.levelCount !== undefined) total += Number(c.levelCount)
            else if (c.levels) total += c.levels.length
        }
        return total
    }

    function datasetColumnWidths() {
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

    DashboardPage {
        id: dash
        anchors.fill: parent
        title: root.vm.activeStep === 3 ? qsTr("Export preview") : qsTr("Statistics & export settings")
        subtitle: root.vm.activeStep === 3
                  ? qsTr("Export the generated analysis dataset with its provenance")
                  : qsTr("Build an analysis dataset from labelled epochs, AOI mapping and events")

        headerSub: Steps {
            id: stepSelector
            model: [
                qsTr("Data sources"),
                qsTr("Conditions & metrics"),
                qsTr("Dataset"),
                qsTr("Export")
            ]
            currentIndex: root.vm.activeStep
            onActivated: (idx) => root.vm.setStep(idx)
        }

        headerActions: [
            Select {
                visible: root.vm.activeStep === 1
                width: 210
                model: root.vm.recipeOptions
                placeholderText: qsTr("Recipe preset")
                onActivated: (idx) => {
                    const opts = root.vm.recipeOptions
                    if (idx >= 0 && idx < opts.length)
                        root.vm.selectRecipePreset(opts[idx].value)
                }
            },
            Button {
                id: refreshButton
                visible: root.vm.activeStep === 0
                text: qsTr("Refresh status")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.retrySources()
            },
            Button {
                id: generatePreviewButton
                visible: root.vm.activeStep === 1 || root.vm.activeStep === 2
                text: qsTr("Generate preview")
                variant: "secondary"
                size: "sm"
                blocked: root.vm.previewBlocked
                onClicked: {
                    if (root.vm.generatePreview() && root.vm.activeStep === 1)
                        root.vm.setStep(2)
                }
            },
            Button {
                visible: root.vm.activeStep === 1 || root.vm.activeStep === 2
                text: qsTr("← Previous")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.setStep(root.vm.activeStep - 1)
            },
            Button {
                id: nextStepButton
                text: root.vm.activeStep < 3 ? qsTr("Next step →") : qsTr("Back to Dataset")
                variant: "primary"
                size: "sm"
                onClicked: root.vm.setStep(root.vm.activeStep < 3 ? root.vm.activeStep + 1 : 2)
            }
        ]

        // ==============================================================
        // Step 0: Data sources — All recordings + Stage Readiness Matrix
        // ==============================================================
        // The step fits the window: only the recording rows scroll, the page itself does not.
        Column {
            id: sourcesStep
            width: parent.width
            visible: root.vm.activeStep === 0
            spacing: Theme.sp4

            // Summary KPI + quick actions bar
            RowLayout {
                id: sourceSummaryBar
                width: parent.width
                spacing: Theme.sp2

                Badge { text: qsTr("Total · %1").arg(root.vm.totalSourceCount); tone: "neutral" }
                Badge { text: qsTr("Ready · %1").arg(root.vm.readySourceCount); tone: "success" }
                Badge { text: qsTr("Included · %1").arg(root.vm.includedSourceCount); tone: "primary" }
                Badge {
                    visible: root.vm.blockedSourceCount > 0
                    text: qsTr("Blocked · %1").arg(root.vm.blockedSourceCount)
                    tone: "danger"
                    fgColor: root.errFg
                    tintColor: Theme.bgSurface
                    borderColor: root.errBorder
                }

                Item { Layout.fillWidth: true }

                Button {
                    id: selectReadyButton
                    text: qsTr("Select all ready")
                    variant: "secondary"
                    size: "sm"
                    enabled: !root.vm.sourcesLoading
                    blocked: root.vm.selectReadyBlocked
                    onClicked: root.vm.selectAllReadySources()
                }
                Button {
                    text: qsTr("Clear")
                    variant: "secondary"
                    size: "sm"
                    enabled: root.vm.includedSourceCount > 0
                    onClicked: root.vm.clearSelectedSources()
                }
            }

            // Source error alert if scan failed
            Rectangle {
                id: sourcesErrorBox
                visible: root.vm.sourcesError !== ""
                width: parent.width
                implicitHeight: errRow.implicitHeight + 20
                radius: Theme.rMd
                color: Theme.bgSurface
                border.width: 1
                border.color: root.errBorder

                RowLayout {
                    id: errRow
                    anchors.fill: parent
                    anchors.margins: 10
                    spacing: Theme.sp3
                    Text {
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                        text: root.vm.sourcesError
                        color: root.errFg
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                    }
                    Button {
                        text: qsTr("Retry")
                        variant: "secondary"
                        size: "sm"
                        onClicked: root.vm.retrySources()
                    }
                }
            }

            Card {
                width: parent.width

                Column {
                    width: parent.width
                    spacing: Theme.sp2

                    RowLayout {
                        id: readinessHeader
                        width: parent.width
                        Text {
                            Layout.fillWidth: true
                            text: qsTr("Recording Readiness & Statistical Eligibility")
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsSection
                            font.weight: Font.DemiBold
                        }
                        Text {
                            text: root.vm.sourcesLoading
                                  ? qsTr("Checking recording stages…")
                                  : qsTr("Only recordings with checked stages and READY status can enter Statistics")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }

                    // Column headers
                    Rectangle {
                        id: readinessColumnHeader
                        width: parent.width
                        height: 34
                        radius: Theme.rSm
                        color: Theme.bgSubtle
                        border.width: 1
                        border.color: Theme.borderDefault

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: Theme.sp3
                            anchors.rightMargin: Theme.sp3
                            spacing: Theme.sp2

                            Text { Layout.preferredWidth: 52; text: qsTr("Include"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold }
                            Text { Layout.preferredWidth: 168; text: qsTr("Recording"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold }
                            Text { Layout.preferredWidth: 88; text: qsTr("Events"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold }
                            Text { Layout.preferredWidth: 96; text: qsTr("Sync / Source"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold }
                            Text { Layout.preferredWidth: 92; text: qsTr("AOI Review"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold }
                            Text { Layout.preferredWidth: 112; text: qsTr("Epoch Review"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold }
                            Text { Layout.fillWidth: true; text: qsTr("Eligibility & Blocking Stage"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold }
                        }
                    }

                    // Empty placeholder when project has 0 recordings
                    Rectangle {
                        id: noRecordingsBox
                        visible: root.vm.recordingSources.length === 0
                        width: parent.width
                        height: 84
                        radius: Theme.rMd
                        color: Theme.bgSubtle
                        border.width: 1
                        border.color: Theme.borderDefault

                        Text {
                            anchors.centerIn: parent
                            text: root.vm.sourcesLoading
                                  ? qsTr("Loading project recordings and checking pipeline readiness…")
                                  : qsTr("No recordings found in this project yet. Import recordings first.")
                            color: Theme.textSecondary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                        }
                    }

                    // Per-recording rows, in their own scroll area under the fixed headers.
                    Flickable {
                        id: recordingScroll
                        // Height left in the window after the bar, the alert, the card padding
                        // (16 + 16) and the two header rows with their gaps.
                        readonly property real room: dash.viewportHeight - 1
                            - sourceSummaryBar.height - sourcesStep.spacing
                            - (sourcesErrorBox.visible ? sourcesErrorBox.height + sourcesStep.spacing : 0)
                            - 32 - readinessHeader.height - readinessColumnHeader.height - 2 * Theme.sp2
                        visible: root.vm.recordingSources.length > 0
                        width: parent.width
                        height: visible ? Math.max(120, Math.min(recordingList.implicitHeight, room)) : 0
                        contentWidth: width
                        contentHeight: recordingList.implicitHeight
                        clip: true
                        boundsBehavior: Flickable.StopAtBounds
                        interactive: contentHeight > height

                    Column {
                        id: recordingList
                        width: parent.width
                        spacing: 6

                        Repeater {
                            model: root.vm.recordingSources
                            delegate: Rectangle {
                                required property var modelData
                                width: parent.width
                                height: 56
                                radius: Theme.rMd
                                color: modelData.included
                                       ? Theme.primarySubtle
                                       : Theme.bgSurface
                                border.width: 1
                                border.color: modelData.included
                                              ? Theme.primaryBorder
                                              : (modelData.ready ? Theme.borderDefault : root.errBorder)

                                RowLayout {
                                    anchors.fill: parent
                                    anchors.leftMargin: Theme.sp3
                                    anchors.rightMargin: Theme.sp3
                                    spacing: Theme.sp2

                                    // 1. Include checkbox (disabled if BLOCKED)
                                    Item {
                                        Layout.preferredWidth: 52
                                        Layout.fillHeight: true
                                        Checkbox {
                                            anchors.centerIn: parent
                                            enabled: !!modelData.ready
                                            checked: !!modelData.included
                                            onToggled: {
                                                root.vm.toggleSourceIncluded(modelData.id)
                                                checked = Qt.binding(() => !!modelData.included)
                                            }
                                        }
                                        // A disabled checkbox takes no clicks: a tap on a blocked row explains why.
                                        TapHandler {
                                            enabled: !modelData.ready
                                            onTapped: root.vm.toggleSourceIncluded(modelData.id)
                                        }
                                    }

                                    // 2. Recording + Participant
                                    Column {
                                        Layout.preferredWidth: 168
                                        spacing: 2
                                        Text {
                                            width: parent.width
                                            text: modelData.name || modelData.id
                                            elide: Text.ElideRight
                                            color: Theme.textPrimary
                                            font.family: Theme.fontFamily
                                            font.pixelSize: Theme.fsControl
                                            font.weight: Theme.weightSemibold
                                        }
                                        Text {
                                            width: parent.width
                                            text: qsTr("Subject: %1").arg(modelData.participant || "—")
                                            elide: Text.ElideRight
                                            color: Theme.textMuted
                                            font.family: Theme.fontFamily
                                            font.pixelSize: Theme.fsMicro
                                        }
                                    }

                                    // 3. Events check pill
                                    Item {
                                        Layout.preferredWidth: 88
                                        height: 26
                                        Rectangle {
                                            width: parent.width
                                            height: 24
                                            anchors.verticalCenter: parent.verticalCenter
                                            radius: 4
                                            color: root.stageBg(modelData.eventsState)
                                            border.width: 1
                                            border.color: root.stageBorder(modelData.eventsState)
                                            Text {
                                                anchors.centerIn: parent
                                                width: parent.width - 8
                                                horizontalAlignment: Text.AlignHCenter
                                                elide: Text.ElideRight
                                                text: root.stageGlyph(modelData.eventsState) + (modelData.eventsLabel || "")
                                                color: root.stageFg(modelData.eventsState)
                                                font.family: Theme.fontFamily
                                                font.pixelSize: Theme.fsMicro
                                                font.weight: Theme.weightSemibold
                                            }
                                        }
                                    }

                                    // 4. Sync / Source check pill
                                    Item {
                                        Layout.preferredWidth: 96
                                        height: 26
                                        Rectangle {
                                            width: parent.width
                                            height: 24
                                            anchors.verticalCenter: parent.verticalCenter
                                            radius: 4
                                            color: root.stageBg(modelData.sourceState)
                                            border.width: 1
                                            border.color: root.stageBorder(modelData.sourceState)
                                            Text {
                                                anchors.centerIn: parent
                                                width: parent.width - 8
                                                horizontalAlignment: Text.AlignHCenter
                                                elide: Text.ElideRight
                                                text: root.stageGlyph(modelData.sourceState) + (modelData.sourceStageLabel || "")
                                                color: root.stageFg(modelData.sourceState)
                                                font.family: Theme.fontFamily
                                                font.pixelSize: Theme.fsMicro
                                                font.weight: Theme.weightSemibold
                                            }
                                        }
                                    }

                                    // 5. AOI Review check pill
                                    Item {
                                        Layout.preferredWidth: 92
                                        height: 26
                                        Rectangle {
                                            width: parent.width
                                            height: 24
                                            anchors.verticalCenter: parent.verticalCenter
                                            radius: 4
                                            color: root.stageBg(modelData.aoiState)
                                            border.width: 1
                                            border.color: root.stageBorder(modelData.aoiState)
                                            Text {
                                                anchors.centerIn: parent
                                                width: parent.width - 8
                                                horizontalAlignment: Text.AlignHCenter
                                                elide: Text.ElideRight
                                                text: root.stageGlyph(modelData.aoiState) + (modelData.aoiLabel || "")
                                                color: root.stageFg(modelData.aoiState)
                                                font.family: Theme.fontFamily
                                                font.pixelSize: Theme.fsMicro
                                                font.weight: Theme.weightSemibold
                                            }
                                        }
                                    }

                                    // 6. Epoch Review check pill
                                    Item {
                                        Layout.preferredWidth: 112
                                        height: 26
                                        Rectangle {
                                            width: parent.width
                                            height: 24
                                            anchors.verticalCenter: parent.verticalCenter
                                            radius: 4
                                            color: root.stageBg(modelData.epochState)
                                            border.width: 1
                                            border.color: root.stageBorder(modelData.epochState)
                                            Text {
                                                anchors.centerIn: parent
                                                width: parent.width - 8
                                                horizontalAlignment: Text.AlignHCenter
                                                elide: Text.ElideRight
                                                text: root.stageGlyph(modelData.epochState) + (modelData.epochLabel || "")
                                                color: root.stageFg(modelData.epochState)
                                                font.family: Theme.fontFamily
                                                font.pixelSize: Theme.fsMicro
                                                font.weight: Theme.weightSemibold
                                            }
                                        }
                                    }

                                    // 7. Overall readiness badge + blocking explanation + quick action
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: Theme.sp2

                                        Badge {
                                            text: modelData.allStagesChecked
                                                  ? qsTr("✓ All Checked")
                                                  : (modelData.ready ? qsTr("Ready (Base)") : qsTr("Blocked"))
                                            tone: modelData.allStagesChecked
                                                  ? "success"
                                                  : (modelData.ready ? "primary" : "danger")
                                            // Blocked uses the page's cool wine outline, not the bright danger tint.
                                            fgColor: tone === "danger" ? root.errFg : "transparent"
                                            tintColor: tone === "danger" ? Theme.bgSurface : "transparent"
                                            borderColor: tone === "danger" ? root.errBorder : "transparent"
                                        }

                                        Text {
                                            Layout.fillWidth: true
                                            text: modelData.blockingReason || ""
                                            wrapMode: Text.Wrap
                                            maximumLineCount: 2
                                            elide: Text.ElideRight
                                            color: modelData.ready ? Theme.textSecondary : root.errFg
                                            font.family: Theme.fontFamily
                                            font.pixelSize: Theme.fsHelper
                                        }

                                        Button {
                                            visible: modelData.blockingStage === "epoch"
                                            text: qsTr("Go to Epoch")
                                            variant: "secondary"
                                            size: "sm"
                                            onClicked: root.vm.goToEpoch()
                                        }
                                    }
                                }
                            }
                        }
                    }
                    }
                }
            }
        }

        // ==============================================================
        // Step 1: Conditions & metrics — Symmetric Stacked Layout + 3-Col Metric Grid
        // ==============================================================
        Column {
            width: parent.width
            visible: root.vm.activeStep === 1
            spacing: Theme.sp4

            // Top Full-Width Card: Conditions & Factor Coding
            Card {
                id: conditionsCard
                width: parent.width

                Column {
                    width: parent.width
                    spacing: Theme.sp3

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp2

                        Text {
                            text: qsTr("Conditions & Factor Coding")
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsSection
                            font.weight: Font.DemiBold
                        }
                        Badge {
                            text: qsTr("%1 rec(s) included").arg(root.vm.includedSourceCount)
                            tone: root.vm.includedSourceCount > 0 ? "info" : "danger"
                        }
                        Text {
                            visible: root.vm.conditionSummary.length > 0
                            text: qsTr("%1 factors · %2 levels")
                                  .arg(root.vm.conditionSummary.length)
                                  .arg(root.totalConditionLevels())
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }

                        Item { Layout.fillWidth: true }

                        Row {
                            visible: root.vm.includedRecordingChips.length > 0
                            spacing: 6

                            Repeater {
                                model: root.vm.includedRecordingChips.slice(0, 3)
                                delegate: Rectangle {
                                    required property var modelData
                                    height: 24
                                    width: Math.min(200, chipTxt.implicitWidth + 16)
                                    radius: 12
                                    color: Theme.bgSubtle
                                    border.width: 1
                                    border.color: Theme.borderDefault

                                    Text {
                                        id: chipTxt
                                        anchors.centerIn: parent
                                        width: Math.min(184, implicitWidth)
                                        elide: Text.ElideRight
                                        text: "✓ " + modelData.name + " · " + modelData.participant
                                        color: Theme.textSecondary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsMicro
                                        font.weight: Theme.weightMedium
                                    }
                                }
                            }

                            Badge {
                                visible: root.vm.includedRecordingChips.length > 3
                                text: "+" + (root.vm.includedRecordingChips.length - 3)
                                tone: "neutral"
                            }
                        }
                    }

                    Text {
                        width: parent.width
                        wrapMode: Text.WordWrap
                        text: qsTr("Factors and levels follow the published Epoch design. Uncheck recordings in Data sources to exclude them.")
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsHelper
                        lineHeight: Theme.lhNormal
                    }

                    Rectangle {
                        visible: root.vm.conditionSummary.length === 0
                        width: parent.width
                        height: 60
                        radius: Theme.rMd
                        color: Theme.bgSubtle
                        border.width: 1
                        border.color: Theme.borderDefault
                        Text {
                            anchors.centerIn: parent
                            width: parent.width - 24
                            horizontalAlignment: Text.AlignHCenter
                            wrapMode: Text.WordWrap
                            text: qsTr("No finalized Epoch factor design found among included recordings yet.")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }

                    // Equal-height symmetric Factor grid
                    GridLayout {
                        visible: root.vm.conditionSummary.length > 0
                        width: parent.width
                        columns: root.vm.conditionSummary.length <= 1 ? 1
                               : (root.vm.conditionSummary.length >= 3 ? 3 : 2)
                        columnSpacing: Theme.sp3
                        rowSpacing: Theme.sp3

                        Repeater {
                            model: root.vm.conditionSummary
                            delegate: Rectangle {
                                required property var modelData
                                Layout.fillWidth: true
                                Layout.preferredWidth: 1
                                Layout.fillHeight: true
                                implicitHeight: factorCol.implicitHeight + 22
                                radius: Theme.rMd
                                color: Theme.bgSubtle
                                border.width: 1
                                border.color: Theme.borderDefault

                                Column {
                                    id: factorCol
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.top: parent.top
                                    anchors.margins: 11
                                    spacing: Theme.sp2

                                    RowLayout {
                                        width: parent.width
                                        spacing: Theme.sp2
                                        Text {
                                            Layout.fillWidth: true
                                            elide: Text.ElideRight
                                            text: modelData.factorName
                                            color: Theme.textPrimary
                                            font.family: Theme.fontFamily
                                            font.pixelSize: Theme.fsLabel
                                            font.weight: Font.DemiBold
                                        }
                                        Text {
                                            text: qsTr("%1 levels").arg(
                                                modelData.levelCount !== undefined
                                                ? modelData.levelCount
                                                : ((modelData.levels || []).length)
                                            )
                                            color: Theme.textMuted
                                            font.family: Theme.fontFamily
                                            font.pixelSize: Theme.fsMicro
                                        }
                                    }

                                    Flow {
                                        width: parent.width
                                        spacing: 6

                                        Repeater {
                                            model: modelData.levels || []
                                            delegate: Rectangle {
                                                required property var modelData
                                                height: 24
                                                width: lvlRow.implicitWidth + 14
                                                radius: 6
                                                color: Theme.bgSurface
                                                border.width: 1
                                                border.color: Theme.borderDefault

                                                Row {
                                                    id: lvlRow
                                                    anchors.centerIn: parent
                                                    spacing: 5
                                                    Text {
                                                        text: modelData.code
                                                        color: Theme.primary
                                                        font.family: Theme.fontFamily
                                                        font.pixelSize: Theme.fsMicro
                                                        font.weight: Theme.weightSemibold
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // Bottom Full-Width Card: 3-Column Symmetric Metric Library
            Card {
                id: metricLibraryCard
                width: parent.width

                Column {
                    width: parent.width
                    spacing: Theme.sp3

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp2

                        Text {
                            text: qsTr("Metric library")
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsSection
                            font.weight: Font.DemiBold
                        }
                        Badge {
                            text: qsTr("%1 / %2 selected")
                                  .arg(root.vm.selectedMetricCount)
                                  .arg(root.vm.metricCatalog.length)
                            tone: "info"
                        }
                        Text {
                            text: qsTr("Choose dependent measures aggregated per epoch × AOI cell")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }

                        Item { Layout.fillWidth: true }

                        Button {
                            text: qsTr("Select all")
                            variant: "secondary"
                            size: "sm"
                            enabled: root.vm.metricCatalog.length > 0
                            onClicked: root.vm.selectAllAvailableMetrics()
                        }
                        Button {
                            text: qsTr("Clear")
                            variant: "secondary"
                            size: "sm"
                            enabled: root.vm.selectedMetricCount > 0
                            onClicked: root.vm.clearSelectedMetrics()
                        }
                    }

                    // Category Filter Chips
                    Flow {
                        visible: root.vm.metricCategories.length > 1
                        width: parent.width
                        spacing: Theme.sp2

                        Repeater {
                            model: root.vm.metricCategories
                            delegate: Rectangle {
                                required property var modelData
                                readonly property bool isActive: String(modelData.name || "") === root.effectiveMetricCategory
                                height: 26
                                width: catChipTxt.implicitWidth + 20
                                radius: 13
                                color: isActive ? Theme.primarySubtle : Theme.bgSubtle
                                border.width: 1
                                border.color: isActive ? Theme.primaryBorder : Theme.borderDefault

                                Text {
                                    id: catChipTxt
                                    anchors.centerIn: parent
                                    text: modelData.name === "All"
                                          ? qsTr("All (%1)").arg(modelData.count)
                                          : qsTr("%1 (%2)").arg(modelData.name).arg(modelData.count)
                                    color: isActive ? Theme.primary : Theme.textSecondary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: 12
                                    font.weight: isActive ? Font.DemiBold : Font.Medium
                                }

                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: root.activeMetricCategory = String(modelData.name || "All")
                                }
                            }
                        }
                    }

                    // 3-Column Uniform-Height Metric Grid
                    GridLayout {
                        id: metricGrid
                        width: parent.width
                        columns: 3
                        columnSpacing: Theme.sp3
                        rowSpacing: Theme.sp2

                        Repeater {
                            model: root.filteredMetrics()
                            delegate: Rectangle {
                                required property var modelData
                                Layout.fillWidth: true
                                Layout.preferredWidth: 1
                                implicitHeight: 58
                                radius: Theme.rMd
                                color: modelData.available === false ? "#FAFAFA"
                                       : (modelData.checked ? Theme.primarySubtle : Theme.bgSurface)
                                border.width: 1
                                border.color: modelData.available === false ? Theme.borderDefault
                                              : (modelData.checked ? Theme.primaryBorder : Theme.borderDefault)

                                RowLayout {
                                    anchors.fill: parent
                                    anchors.leftMargin: 10
                                    anchors.rightMargin: 10
                                    spacing: Theme.sp2

                                    Checkbox {
                                        Layout.alignment: Qt.AlignVCenter
                                        enabled: modelData.available !== false
                                        checked: !!modelData.checked
                                        onToggled: {
                                            root.vm.toggleMetric(modelData.id)
                                            checked = Qt.binding(() => !!modelData.checked)
                                        }
                                    }

                                    Item {
                                        Layout.fillWidth: true
                                        Layout.fillHeight: true

                                        Column {
                                            anchors.left: parent.left
                                            anchors.right: parent.right
                                            anchors.verticalCenter: parent.verticalCenter
                                            spacing: 2

                                            Text {
                                                width: parent.width
                                                elide: Text.ElideRight
                                                text: modelData.name + (modelData.unit ? " (" + modelData.unit + ")" : "")
                                                color: modelData.available === false ? Theme.textMuted : Theme.textPrimary
                                                font.family: Theme.fontFamily
                                                font.pixelSize: Theme.fsControl
                                                font.weight: modelData.checked ? Theme.weightMedium : Theme.weightRegular
                                            }
                                            Text {
                                                visible: !!modelData.unavailableReason
                                                width: parent.width
                                                elide: Text.ElideRight
                                                text: modelData.unavailableReason || ""
                                                color: Theme.textMuted
                                                font.family: Theme.fontFamily
                                                font.pixelSize: Theme.fsMicro
                                            }
                                        }

                                        MouseArea {
                                            anchors.fill: parent
                                            enabled: modelData.available !== false
                                            cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                                            onClicked: root.vm.toggleMetric(modelData.id)
                                        }
                                    }

                                    Badge {
                                        visible: !!modelData.group
                                        text: modelData.group || ""
                                        tone: modelData.checked ? "info" : "neutral"
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        // ==============================================================
        // Step 2: Dataset — Full-Viewport Dataset preview & Horizontal Scroll
        // ==============================================================
        Item {
            width: parent.width
            height: root.vm.activeStep === 2 ? Math.max(420, dash.viewportHeight) : 0
            visible: root.vm.activeStep === 2

            Rectangle {
                anchors.fill: parent
                color: Theme.bgSurface
                radius: Theme.rLg
                border.width: 1
                border.color: Theme.borderDefault

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 16
                    spacing: Theme.sp3

                    RowLayout {
                        id: datasetHeader
                        Layout.fillWidth: true
                        spacing: Theme.sp2

                        Text {
                            Layout.fillWidth: true
                            text: qsTr("Dataset preview")
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsSection
                            font.weight: Font.DemiBold
                        }
                        Badge {
                            text: root.vm.validationMessage !== ""
                                  ? root.vm.validationMessage
                                  : qsTr("Ready · %1 columns").arg(root.vm.previewColumns.length)
                            tone: root.vm.validationMessage !== "" ? "neutral" : "success"
                        }
                        Text {
                            text: qsTr("%1 rows").arg(root.vm.previewRows.length)
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                        Button {
                            id: materializeButton
                            text: qsTr("Materialize dataset")
                            variant: "primary"
                            size: "sm"
                            blocked: root.vm.materializeBlocked
                            onClicked: root.vm.createDataset()
                        }
                    }

                    Rectangle {
                        id: datasetTablePanel
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        radius: Theme.rMd
                        color: Theme.bgSurface
                        border.width: 1
                        border.color: Theme.borderDefault
                        clip: true

                        Table {
                            id: datasetTable
                            anchors.fill: parent
                            model: root.vm.previewTableModel
                            columnWidths: root.datasetColumnWidths()
                            onSortRequested: (col) => root.vm.previewTableModel.sort(col, datasetTable.sortOrder)
                        }
                        // Generate preview / Materialize: the orbit in the middle of the table.
                        PanelLoadingOverlay {
                            objectName: "datasetLoadingOverlay"
                            active: root.vm.busy
                            text: root.vm.validationMessage
                        }
                    }
                }
            }
        }

        // ==============================================================
        // Step 3: Export view (Q5.9)
        // ==============================================================
        ExportPage {
            id: exportPage
            width: parent.width
            height: root.vm.activeStep === 3 ? Math.max(540, dash.viewportHeight) : 0
            visible: root.vm.activeStep === 3
            vm: root.vm
        }
    }

    GuideTarget { key: "stats.summary"; target: sourceSummaryBar }
    GuideTarget { key: "stats.readiness"; target: readinessHeader }
    GuideTarget { key: "stats.blocking"; target: readinessColumnHeader }
    GuideTarget { key: "stats.selectReady"; target: selectReadyButton }
    GuideTarget { key: "stats.refresh"; target: refreshButton }
    GuideTarget { key: "stats.stepper"; target: stepSelector }
    GuideTarget { key: "stats.next"; target: nextStepButton }
    GuideTarget { key: "stats.conditions"; target: conditionsCard }
    GuideTarget { key: "stats.metrics"; target: metricLibraryCard }
    GuideTarget { key: "stats.generatePreview"; target: generatePreviewButton }
    GuideTarget { key: "stats.datasetStatus"; target: datasetHeader }
    GuideTarget { key: "stats.datasetTable"; target: datasetTablePanel }
    GuideTarget { key: "stats.materialize"; target: materializeButton }

    // In-page guard action "#dataset" (StatisticsViewModel._guard_action): back to the Dataset step.
    Connections {
        target: root.vm
        function onGuardLocalAction(name) {
            if (name === "dataset")
                root.vm.setStep(2)
        }
    }

    GuardHint {
        vm: root.vm
        target: ({
            "sources_none": noRecordingsBox,
            "sources_error": sourcesErrorBox,
            "sources_not_ready": recordingList,
            "sources_not_included": recordingList,
            "metrics_none": metricGrid,
            "export_no_dataset": exportPage.previewArea
        })[root.vm.guardKey] || null
    }
}

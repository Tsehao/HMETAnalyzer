import QtQuick
import QtQuick.Layouts
import Theme
import components

// Marker-driven Epoch segmentation: marker source, pairing rules, preview and save.
Rectangle {
    id: root

    required property var vm

    color: Theme.bgCanvas
    border.width: 1
    border.color: Theme.borderDefault

    component Label: Text {
        color: Theme.textSecondary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsCaption
        verticalAlignment: Text.AlignVCenter
    }

    component Cell: Text {
        color: Theme.textPrimary
        elide: Text.ElideRight
        verticalAlignment: Text.AlignVCenter
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsLabel
        font.features: { "tnum": 1 }
    }

    component HeaderCell: Cell {
        color: Theme.textSecondary
        font.pixelSize: Theme.fsCaption
        font.weight: Font.DemiBold
    }

    component Panel: Rectangle {
        radius: Theme.rLg
        color: Theme.bgSurface
        border.width: 1
        border.color: Theme.borderDefault
        clip: true
    }

    component EmptyHint: Text {
        anchors.centerIn: parent
        color: Theme.textMuted
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsLabel
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: Theme.sp6
        spacing: Theme.sp4

        // Header doubles as the drag region of the frameless dialog.
        Item {
            Layout.fillWidth: true
            Layout.preferredHeight: 44

            DragHandler {
                target: null
                onActiveChanged: if (active) root.vm.startMove()
            }

            RowLayout {
                anchors.fill: parent
                spacing: Theme.sp3

                Rectangle {
                    Layout.preferredWidth: 40
                    Layout.preferredHeight: 40
                    radius: Theme.rMd
                    color: Theme.primarySubtle
                    Icon {
                        anchors.centerIn: parent
                        name: "import"
                        size: 20
                        color: Theme.primary
                    }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 1
                    Text {
                        Layout.fillWidth: true
                        text: root.vm.titleText
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCardTitle
                        font.weight: Font.DemiBold
                    }
                    Text {
                        Layout.fillWidth: true
                        text: root.vm.contextText
                        elide: Text.ElideRight
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                    }
                }
                IconButton {
                    icon: "x"
                    tooltip: qsTr("Close")
                    onClicked: root.vm.close()
                }
            }
        }

        Steps {
            Layout.alignment: Qt.AlignHCenter
            model: [qsTr("Marker source"), qsTr("Define rules"), qsTr("Preview & save")]
            currentIndex: root.vm.stepIndex
        }

        StackLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            currentIndex: root.vm.stepIndex

            // Step 1: marker source
            ColumnLayout {
                spacing: Theme.sp3

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp2
                    Button {
                        variant: "secondary"
                        text: qsTr("Load marker file…")
                        onClicked: root.vm.requestImport()
                    }
                    Button {
                        variant: "secondary"
                        text: qsTr("Scan candidates")
                        onClicked: root.vm.discover()
                    }
                    Label {
                        Layout.fillWidth: true
                        Layout.leftMargin: Theme.sp2
                        elide: Text.ElideRight
                        text: root.vm.candidates.length > 0
                              ? qsTr("Candidate files: %1").arg(root.vm.candidates.map(c => qsTr("%1 (%2)").arg(c.name).arg(c.detail)).join(qsTr(", ")))
                              : qsTr("No candidate marker files in the recording folder")
                    }
                }

                Panel {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 60
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: Theme.sp4
                        anchors.rightMargin: Theme.sp4
                        spacing: Theme.sp2
                        Label { text: "Code" }
                        Input {
                            id: codeInput
                            objectName: "markerCodeInput"
                            Layout.fillWidth: true
                            placeholderText: qsTr("e.g. START_TRIAL_1")
                        }
                        Label { text: qsTr("Frame") }
                        Input {
                            id: frameInput
                            objectName: "markerFrameInput"
                            Layout.preferredWidth: 110
                            placeholderText: "0–" + root.vm.maxFrame
                        }
                        Button {
                            variant: "ghost"
                            text: qsTr("Current frame")
                            onClicked: frameInput.text = String(root.vm.currentFrame())
                        }
                        Button {
                            variant: "secondary"
                            text: qsTr("Add")
                            onClicked: root.vm.addMarker(codeInput.text, frameInput.text)
                        }
                        Rectangle {
                            Layout.preferredWidth: 1
                            Layout.preferredHeight: 28
                            color: Theme.borderDefault
                        }
                        Button {
                            variant: "secondary"
                            text: qsTr("Apply changes")
                            enabled: root.vm.selectedMarkerId !== ""
                            onClicked: root.vm.updateSelectedMarker(codeInput.text, frameInput.text)
                        }
                        Button {
                            variant: "danger-outline"
                            text: qsTr("Delete")
                            enabled: root.vm.selectedMarkerId !== ""
                            onClicked: root.vm.deleteSelectedMarker()
                        }
                    }
                }

                Panel {
                    Layout.fillWidth: true
                    Layout.fillHeight: true

                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 1
                        spacing: 0
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 34
                            color: Theme.bgSubtle
                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: Theme.sp4
                                anchors.rightMargin: Theme.sp4
                                spacing: Theme.sp3
                                HeaderCell { Layout.fillWidth: true; Layout.preferredWidth: 3; text: "Code" }
                                HeaderCell { Layout.preferredWidth: 90; text: qsTr("Frame") }
                                HeaderCell { Layout.preferredWidth: 110; text: qsTr("Source") }
                                HeaderCell { Layout.preferredWidth: 110; text: qsTr("Pairing key") }
                                HeaderCell { Layout.fillWidth: true; Layout.preferredWidth: 2; text: qsTr("Note") }
                            }
                        }
                        ListView {
                            id: markerList
                            objectName: "markerList"
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            clip: true
                            boundsBehavior: Flickable.StopAtBounds
                            model: root.vm.markerRows

                            EmptyHint {
                                parent: markerList
                                visible: markerList.count === 0
                                text: qsTr("No markers yet. Load a file or add them manually")
                            }

                            delegate: Rectangle {
                                id: markerRow
                                required property var modelData
                                readonly property bool selected: modelData.id === root.vm.selectedMarkerId
                                width: ListView.view.width
                                height: 34
                                color: selected ? Theme.primarySubtle : (markerHover.hovered ? Theme.bgHover : "transparent")
                                border.width: selected ? 1 : 0
                                border.color: Theme.primaryBorder
                                HoverHandler { id: markerHover; cursorShape: Qt.PointingHandCursor }
                                TapHandler {
                                    onTapped: {
                                        root.vm.selectMarker(markerRow.modelData.id)
                                        if (root.vm.selectedMarkerId !== "") {
                                            codeInput.text = markerRow.modelData.code
                                            frameInput.text = markerRow.modelData.frame >= 0 ? String(markerRow.modelData.frame) : ""
                                        }
                                    }
                                }
                                RowLayout {
                                    anchors.fill: parent
                                    anchors.leftMargin: Theme.sp4
                                    anchors.rightMargin: Theme.sp4
                                    spacing: Theme.sp3
                                    Cell { Layout.fillWidth: true; Layout.preferredWidth: 3; text: markerRow.modelData.code }
                                    Cell { Layout.preferredWidth: 90; text: markerRow.modelData.frameText }
                                    Cell { Layout.preferredWidth: 110; color: Theme.textSecondary; text: markerRow.modelData.origin }
                                    Cell { Layout.preferredWidth: 110; color: Theme.textSecondary; text: markerRow.modelData.pairKey }
                                    Cell { Layout.fillWidth: true; Layout.preferredWidth: 2; color: Theme.textSecondary; text: markerRow.modelData.note }
                                }
                            }
                        }
                    }
                }
            }

            // Step 2: pairing rules
            ColumnLayout {
                spacing: Theme.sp3

                InlineAlert {
                    Layout.fillWidth: true
                    tone: "info"
                    text: qsTr("Each rule consists of a START, an END and one condition. The START frame is included, the END frame is not.")
                }

                Panel {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 116

                    GridLayout {
                        anchors.fill: parent
                        anchors.leftMargin: Theme.sp4
                        anchors.rightMargin: Theme.sp4
                        columns: 5
                        columnSpacing: Theme.sp2
                        rowSpacing: Theme.sp2

                        Label { text: "START" }
                        Input { id: startInput; objectName: "ruleStartInput"; Layout.fillWidth: true; placeholderText: qsTr("START code") }
                        Label { text: "END" }
                        Input { id: endInput; objectName: "ruleEndInput"; Layout.fillWidth: true; placeholderText: qsTr("END code") }
                        Button {
                            Layout.preferredWidth: 96
                            variant: "secondary"
                            text: qsTr("Add rule")
                            onClicked: {
                                const before = root.vm.ruleRows.length
                                root.vm.addRule(startInput.text, endInput.text)
                                if (root.vm.ruleRows.length > before) {
                                    startInput.text = ""
                                    endInput.text = ""
                                }
                            }
                        }
                        Label { text: qsTr("Factor") }
                        Select {
                            Layout.fillWidth: true
                            model: root.vm.factorOptions
                            currentIndex: root.vm.factorIndex
                            placeholderText: qsTr("Select factor")
                            onActivated: index => root.vm.selectFactor(index)
                        }
                        Label { text: qsTr("Level") }
                        Select {
                            Layout.fillWidth: true
                            model: root.vm.levelOptions
                            currentIndex: root.vm.levelIndex
                            placeholderText: qsTr("Select level")
                            onActivated: index => root.vm.selectLevel(index)
                        }
                        Button {
                            Layout.preferredWidth: 96
                            variant: "secondary"
                            text: qsTr("Save rules")
                            enabled: root.vm.canSaveRules
                            onClicked: root.vm.saveRules()
                        }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp2
                    Label { text: qsTr("Ignored codes") }
                    Input {
                        Layout.fillWidth: true
                        placeholderText: qsTr("Comma separated, e.g. REST,BREAK")
                        text: root.vm.ignoreText
                        onEdited: value => root.vm.setIgnoreText(value)
                    }
                    Badge {
                        visible: root.vm.rulesDirty
                        text: qsTr("Rules not saved")
                        tone: "warning"
                    }
                }

                Panel {
                    Layout.fillWidth: true
                    Layout.fillHeight: true

                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 1
                        spacing: 0
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 34
                            color: Theme.bgSubtle
                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: Theme.sp4
                                anchors.rightMargin: Theme.sp2
                                spacing: Theme.sp3
                                HeaderCell { Layout.fillWidth: true; Layout.preferredWidth: 1; text: "START" }
                                HeaderCell { Layout.fillWidth: true; Layout.preferredWidth: 1; text: "END" }
                                HeaderCell { Layout.fillWidth: true; Layout.preferredWidth: 1; text: qsTr("Factor") }
                                HeaderCell { Layout.fillWidth: true; Layout.preferredWidth: 1; text: qsTr("Level") }
                                Item { Layout.preferredWidth: 32 }
                            }
                        }
                        ListView {
                            id: ruleList
                            objectName: "ruleList"
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            clip: true
                            boundsBehavior: Flickable.StopAtBounds
                            model: root.vm.ruleRows

                            EmptyHint {
                                parent: ruleList
                                visible: ruleList.count === 0
                                text: qsTr("No pairing rules yet")
                            }

                            delegate: Item {
                                id: ruleRow
                                required property var modelData
                                required property int index
                                width: ListView.view.width
                                height: 36
                                RowLayout {
                                    anchors.fill: parent
                                    anchors.leftMargin: Theme.sp4
                                    anchors.rightMargin: Theme.sp2
                                    spacing: Theme.sp3
                                    Cell { Layout.fillWidth: true; Layout.preferredWidth: 1; text: ruleRow.modelData.start }
                                    Cell { Layout.fillWidth: true; Layout.preferredWidth: 1; text: ruleRow.modelData.end }
                                    Cell { Layout.fillWidth: true; Layout.preferredWidth: 1; text: ruleRow.modelData.factorName }
                                    Cell { Layout.fillWidth: true; Layout.preferredWidth: 1; text: ruleRow.modelData.levelName }
                                    IconButton {
                                        icon: "x"
                                        tooltip: qsTr("Delete rule")
                                        onClicked: root.vm.removeRule(ruleRow.index)
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // Step 3: preview and save
            ColumnLayout {
                spacing: Theme.sp3

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp2
                    Label { text: qsTr("Commit mode") }
                    Select {
                        Layout.preferredWidth: 220
                        model: root.vm.modeOptions
                        currentIndex: root.vm.modeIndex
                        onActivated: index => root.vm.selectMode(index)
                    }
                    Button {
                        variant: "secondary"
                        text: qsTr("Generate preview")
                        enabled: root.vm.canPreview
                        onClicked: root.vm.runPreview()
                    }
                    Label {
                        Layout.fillWidth: true
                        Layout.leftMargin: Theme.sp2
                        elide: Text.ElideRight
                        text: root.vm.countsText
                    }
                    Button {
                        variant: "primary"
                        text: qsTr("Save generated intervals")
                        enabled: root.vm.canCommit
                        onClicked: root.vm.requestCommit()
                    }
                }

                InlineAlert {
                    Layout.fillWidth: true
                    visible: root.vm.confirmingCommit
                    tone: "warning"
                    title: qsTr("Confirm save")
                    text: root.vm.confirmText
                    actionText: qsTr("Confirm")
                    onActionTriggered: root.vm.confirmCommit()
                }

                Repeater {
                    model: root.vm.diagnostics
                    delegate: InlineAlert {
                        required property var modelData
                        Layout.fillWidth: true
                        tone: modelData.tone
                        text: modelData.text
                    }
                }

                Panel {
                    Layout.fillWidth: true
                    Layout.fillHeight: true

                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 1
                        spacing: 0
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 34
                            color: Theme.bgSubtle
                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: Theme.sp4
                                anchors.rightMargin: Theme.sp4
                                spacing: Theme.sp3
                                HeaderCell { Layout.preferredWidth: 90; text: qsTr("Start frame") }
                                HeaderCell { Layout.preferredWidth: 90; text: qsTr("End frame") }
                                HeaderCell { Layout.fillWidth: true; Layout.preferredWidth: 3; text: qsTr("Condition") }
                                HeaderCell { Layout.fillWidth: true; Layout.preferredWidth: 2; text: qsTr("Start marker") }
                                HeaderCell { Layout.fillWidth: true; Layout.preferredWidth: 2; text: qsTr("End marker") }
                                HeaderCell { Layout.preferredWidth: 130; text: qsTr("Alignment residual (ms)") }
                            }
                        }
                        ListView {
                            id: previewList
                            objectName: "previewList"
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            clip: true
                            boundsBehavior: Flickable.StopAtBounds
                            model: root.vm.previewRows

                            EmptyHint {
                                parent: previewList
                                visible: previewList.count === 0
                                text: qsTr("Save the rules, then click “Generate preview”")
                            }

                            delegate: Rectangle {
                                id: previewRow
                                required property var modelData
                                required property int index
                                width: ListView.view.width
                                height: 34
                                color: previewHover.hovered ? Theme.bgHover : "transparent"
                                HoverHandler { id: previewHover; cursorShape: Qt.PointingHandCursor }
                                TapHandler { onTapped: root.vm.seekPreviewRow(previewRow.index) }
                                RowLayout {
                                    anchors.fill: parent
                                    anchors.leftMargin: Theme.sp4
                                    anchors.rightMargin: Theme.sp4
                                    spacing: Theme.sp3
                                    Cell { Layout.preferredWidth: 90; text: previewRow.modelData.startFrame }
                                    Cell { Layout.preferredWidth: 90; text: previewRow.modelData.endFrame }
                                    Cell { Layout.fillWidth: true; Layout.preferredWidth: 3; text: previewRow.modelData.condition }
                                    Cell { Layout.fillWidth: true; Layout.preferredWidth: 2; elide: Text.ElideMiddle; color: Theme.textSecondary; text: previewRow.modelData.startMarker }
                                    Cell { Layout.fillWidth: true; Layout.preferredWidth: 2; elide: Text.ElideMiddle; color: Theme.textSecondary; text: previewRow.modelData.endMarker }
                                    Cell { Layout.preferredWidth: 130; color: Theme.textSecondary; text: previewRow.modelData.residual }
                                }
                            }
                        }
                    }
                }
            }
        }

        // Footer: status and step navigation.
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp2

            Rectangle {
                Layout.preferredWidth: 8
                Layout.preferredHeight: 8
                radius: height / 2
                color: root.vm.statusTone === "danger" ? Theme.danger
                     : root.vm.statusTone === "warning" ? Theme.warning
                     : root.vm.statusTone === "success" ? Theme.success : Theme.primary
            }
            Text {
                objectName: "markerStatus"
                Layout.fillWidth: true
                text: root.vm.statusText
                elide: Text.ElideRight
                color: root.vm.statusTone === "danger" ? Theme.danger : Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
            }
            Button {
                variant: "ghost"
                text: qsTr("Cancel confirmation")
                visible: root.vm.confirmingCommit
                onClicked: root.vm.cancelCommit()
            }
            Button {
                variant: "secondary"
                text: qsTr("Back")
                enabled: root.vm.stepIndex > 0
                onClicked: root.vm.setStep(root.vm.stepIndex - 1)
            }
            Button {
                variant: root.vm.stepIndex < 2 ? "primary" : "secondary"
                text: root.vm.stepIndex < 2 ? qsTr("Next") : qsTr("Finish")
                onClicked: root.vm.stepIndex < 2 ? root.vm.setStep(root.vm.stepIndex + 1) : root.vm.close()
            }
        }
    }
}

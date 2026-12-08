import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Theme
import components

// YOLO semantic AOI: detector model, target classes, colour, scope and confidence.
Rectangle {
    id: root

    required property var vm

    color: Theme.bgCanvas
    border.width: 1
    border.color: Theme.borderDefault

    component FieldLabel: Text {
        color: Theme.textPrimary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsLabel
        font.weight: Font.Medium
    }

    component Hint: Text {
        color: Theme.textMuted
        wrapMode: Text.WordWrap
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsCaption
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
                        name: "target"
                        size: 20
                        color: Theme.primary
                    }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 1
                    Text {
                        Layout.fillWidth: true
                        text: root.vm.isEditMode ? qsTr("Edit YOLO semantic AOI") : qsTr("New YOLO semantic AOI")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCardTitle
                        font.weight: Font.DemiBold
                    }
                    Text {
                        Layout.fillWidth: true
                        text: root.vm.sourceText !== ""
                              ? qsTr("A pretrained detector finds objects frame by frame · Source: %1").arg(root.vm.sourceText)
                              : qsTr("A pretrained detector finds objects frame by frame, no manual segmentation needed")
                        elide: Text.ElideRight
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                    }
                }
                IconButton {
                    icon: "x"
                    tooltip: qsTr("Close")
                    enabled: !root.vm.busy
                    onClicked: root.vm.cancel()
                }
            }
        }

        Flickable {
            id: body
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: width
            contentHeight: form.implicitHeight
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar { policy: body.contentHeight > body.height ? ScrollBar.AsNeeded : ScrollBar.AlwaysOff }

            ColumnLayout {
                id: form
                width: body.width - Theme.sp2
                spacing: Theme.sp4
                enabled: !root.vm.busy

                // Model + reference semantics side by side.
                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp3
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: 6
                        FieldLabel { text: qsTr("Detection model") }
                        Select {
                            Layout.fillWidth: true
                            model: root.vm.modelOptions
                            currentIndex: root.vm.modelIndex
                            onActivated: (idx) => root.vm.setModelIndex(idx)
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: 6
                        FieldLabel { text: qsTr("Reference semantics") }
                        Select {
                            Layout.fillWidth: true
                            model: root.vm.presetOptions
                            currentIndex: root.vm.presetIndex
                            onActivated: (idx) => root.vm.setPresetIndex(idx)
                        }
                    }
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    FieldLabel { text: qsTr("AOI name") }
                    Input {
                        id: nameInput
                        Layout.fillWidth: true
                        placeholderText: qsTr("e.g. vehicles in own lane")
                        text: root.vm.name
                        onEdited: (t) => root.vm.setName(t)
                    }
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    RowLayout {
                        Layout.fillWidth: true
                        FieldLabel { text: qsTr("Detection classes"); Layout.fillWidth: true }
                        Badge {
                            text: String(root.vm.selectedClasses.length)
                            tone: root.vm.selectedClasses.length > 0 ? "info" : "neutral"
                        }
                    }
                    Flow {
                        Layout.fillWidth: true
                        spacing: Theme.sp2
                        Repeater {
                            model: root.vm.supportedClasses
                            delegate: Chip {
                                id: classChip
                                required property string modelData
                                text: modelData
                                checked: root.vm.selectedClasses.indexOf(modelData) >= 0
                                onToggled: {
                                    root.vm.toggleClass(modelData)
                                    // Chip.flip() assigns checked; re-bind it to the VM.
                                    classChip.checked = Qt.binding(() => root.vm.selectedClasses.indexOf(classChip.modelData) >= 0)
                                }
                            }
                        }
                    }
                    Hint {
                        Layout.fillWidth: true
                        text: qsTr("Pick the model's raw classes; one AOI can merge several classes (e.g. car + truck + bus).")
                    }
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    FieldLabel { text: qsTr("Colour") }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Theme.sp2
                        Repeater {
                            model: root.vm.palette
                            delegate: Rectangle {
                                id: swatch
                                required property string modelData
                                readonly property bool selected: root.vm.color.toUpperCase() === modelData.toUpperCase()
                                Layout.preferredWidth: 26
                                Layout.preferredHeight: 26
                                radius: height / 2
                                color: modelData
                                border.width: selected ? 2 : 1
                                border.color: selected ? Theme.textPrimary : Theme.borderDefault
                                Rectangle {
                                    anchors.centerIn: parent
                                    visible: swatch.selected
                                    width: 8; height: 8; radius: height / 2
                                    color: "white"
                                }
                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: root.vm.setColor(swatch.modelData)
                                }
                            }
                        }
                        Item { Layout.fillWidth: true }
                        Input {
                            Layout.preferredWidth: 110
                            text: root.vm.color
                            onEdited: (t) => root.vm.setColor(t)
                        }
                    }
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    FieldLabel { text: qsTr("Applies to") }
                    Segmented {
                        Layout.fillWidth: true
                        model: [qsTr("All recordings"), qsTr("Selected recordings")]
                        currentIndex: root.vm.scopeIndex
                        onActivated: (idx) => root.vm.setScopeIndex(idx)
                    }
                    Rectangle {
                        Layout.fillWidth: true
                        visible: root.vm.scopeIndex === 1
                        Layout.preferredHeight: Math.min(recList.contentHeight, 168) + recHead.height + Theme.sp2 * 2
                        radius: Theme.rMd
                        color: Theme.bgSurface
                        border.width: 1
                        border.color: Theme.borderDefault
                        clip: true

                        RowLayout {
                            id: recHead
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.top: parent.top
                            anchors.margins: Theme.sp2
                            height: 28
                            Text {
                                Layout.fillWidth: true
                                text: root.vm.recordingSummary
                                color: Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                            }
                            Button { text: qsTr("Select all"); variant: "ghost"; size: "sm"; onClicked: root.vm.setAllRecordings(true) }
                            Button { text: qsTr("Clear"); variant: "ghost"; size: "sm"; onClicked: root.vm.setAllRecordings(false) }
                        }
                        ListView {
                            id: recList
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.top: recHead.bottom
                            anchors.bottom: parent.bottom
                            anchors.margins: Theme.sp2
                            clip: true
                            boundsBehavior: Flickable.StopAtBounds
                            model: root.vm.recordings
                            delegate: Checkbox {
                                required property var modelData
                                width: ListView.view ? ListView.view.width : 0
                                text: modelData.label
                                checkState: modelData.checked ? Qt.Checked : Qt.Unchecked
                                onToggled: root.vm.toggleRecording(modelData.id)
                            }
                        }
                    }
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    RowLayout {
                        Layout.fillWidth: true
                        FieldLabel { text: qsTr("Confidence threshold"); Layout.fillWidth: true }
                        Text {
                            text: root.vm.confidence.toFixed(2)
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.features: { "tnum": 1 }
                        }
                    }
                    Slider {
                        Layout.fillWidth: true
                        from: 0.05
                        to: 0.95
                        stepSize: 0.05
                        value: root.vm.confidence
                        onMoved: (v) => root.vm.setConfidence(v)
                    }
                    Hint {
                        Layout.fillWidth: true
                        text: qsTr("Detections below this confidence are ignored. Raise it to reduce false positives, lower it to reduce misses.")
                    }
                }
            }
        }

        InlineAlert {
            Layout.fillWidth: true
            visible: root.vm.errorText !== ""
            tone: "danger"
            text: root.vm.errorText
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp2
            Item { Layout.fillWidth: true }
            Button {
                text: qsTr("Cancel")
                variant: "secondary"
                enabled: !root.vm.busy
                onClicked: root.vm.cancel()
            }
            Button {
                text: root.vm.isEditMode ? qsTr("Save changes") : qsTr("Save AOI")
                variant: "primary"
                icon: "save"
                loading: root.vm.busy
                enabled: !root.vm.busy
                onClicked: root.vm.save()
            }
        }
    }
}

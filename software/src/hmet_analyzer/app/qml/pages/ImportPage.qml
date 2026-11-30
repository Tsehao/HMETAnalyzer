import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components
import "templates"

// Data Import page (Q5.12, T3 FormPage + Steps + folder DropArea + Checklist).
Item {
    id: root

    required property var vm

    FormPage {
        anchors.fill: parent
        title: qsTr("Data Import")
        subtitle: qsTr("Select a device adapter, validate raw recordings, and import into this project")
        maxContentWidth: 920

        Steps {
            width: parent.width
            model: [
                qsTr("Source & adapter"),
                qsTr("Validate schema"),
                qsTr("Import")
            ]
            currentIndex: root.vm.activeStep
        }

        // Source & DropArea card
        Card {
            width: parent.width

            Column {
                width: parent.width
                spacing: Theme.sp3

                Text {
                    text: qsTr("1. Source directory & device adapter")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsSection
                    font.weight: Font.DemiBold
                }

                RowLayout {
                    id: adapterRow
                    width: parent.width
                    spacing: Theme.sp3

                    Text {
                        Layout.preferredWidth: 130
                        text: qsTr("Device adapter")
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                    }
                    Select {
                        Layout.fillWidth: true
                        model: root.vm.adapters
                        currentIndex: root.vm.adapterIndex
                        onActivated: function(idx) {
                            root.vm.adapterId = root.vm.adapters[idx].value
                        }
                    }
                }

                RowLayout {
                    id: sourceRow
                    width: parent.width
                    spacing: Theme.sp2

                    Text {
                        Layout.preferredWidth: 130
                        text: qsTr("Source folder")
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                    }
                    Input {
                        Layout.fillWidth: true
                        placeholderText: qsTr("Select or drop raw device export folder...")
                        text: root.vm.sourcePath
                        onTextChanged: root.vm.sourcePath = text
                    }
                    Button {
                        text: qsTr("Browse…")
                        variant: "secondary"
                        size: "sm"
                        onClicked: root.vm.browseDirectory()
                    }
                }

                // Folder DropArea
                Rectangle {
                    id: dropBox
                    width: parent.width
                    height: 76
                    radius: Theme.rMd
                    color: dropArea.containsDrag ? Theme.primarySubtle : Theme.bgSubtle
                    border.width: 1
                    border.color: dropArea.containsDrag ? Theme.primary : Theme.borderDefault

                    Column {
                        anchors.centerIn: parent
                        spacing: 2
                        Text {
                            anchors.horizontalCenter: parent.horizontalCenter
                            text: dropArea.containsDrag ? qsTr("Drop folder to select source") : qsTr("Drag and drop a raw recording folder here")
                            color: dropArea.containsDrag ? Theme.primary : Theme.textSecondary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: Font.Medium
                        }
                        Text {
                            anchors.horizontalCenter: parent.horizontalCenter
                            text: qsTr("Supports Sol Glasses, AIS Glasses, and MindLink export directories")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }

                    DropArea {
                        id: dropArea
                        anchors.fill: parent
                        onDropped: function(drop) {
                            if (drop.hasUrls && drop.urls.length > 0) {
                                root.vm.acceptDroppedUrl(String(drop.urls[0]))
                            }
                        }
                    }
                }

                RowLayout {
                    width: parent.width
                    Item { Layout.fillWidth: true }
                    Button {
                        id: inspectButton
                        text: qsTr("Inspect Source Data")
                        variant: "secondary"
                        size: "sm"
                        enabled: root.vm.canInspect
                        blocked: root.vm.inspectBlocked
                        onClicked: root.vm.inspectSource()
                    }
                }
            }
        }

        // Validation checklist card
        Card {
            id: checklistCard
            width: parent.width

            Column {
                width: parent.width
                spacing: Theme.sp3

                RowLayout {
                    width: parent.width
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("2. Validation checklist")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                    Badge {
                        text: root.vm.inspectionStatus
                        tone: root.vm.inspectionTone === "ok" ? "success" : (root.vm.inspectionTone === "err" ? "danger" : "neutral")
                    }
                }

                Checklist {
                    width: parent.width
                    model: root.vm.checklistItems
                }
            }
        }

        // Import execution card
        Card {
            id: importCard
            width: parent.width

            Column {
                width: parent.width
                spacing: Theme.sp3

                RowLayout {
                    width: parent.width
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("3. Import & package creation")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                    Text {
                        text: root.vm.taskStatus
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }

                ProgressBar {
                    width: parent.width
                    value: root.vm.progressValue
                }

                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Item { Layout.fillWidth: true }
                    Button {
                        text: qsTr("Retry")
                        variant: "secondary"
                        size: "sm"
                        visible: root.vm.canRetry
                        onClicked: root.vm.retryImport()
                    }
                    Button {
                        text: qsTr("Cancel")
                        variant: "secondary"
                        size: "sm"
                        enabled: root.vm.importRunning
                        onClicked: root.vm.cancelImport()
                    }
                    Button {
                        id: startImportButton
                        text: qsTr("Start Import")
                        variant: "primary"
                        size: "sm"
                        enabled: root.vm.canImport
                        blocked: root.vm.importBlocked
                        onClicked: root.vm.startImport()
                    }
                }
            }
        }
    }

    // Workflow guard hint: frames what has to be done first (vm.guardKey).
    GuardHint {
        vm: root.vm
        target: ({ "choose_source": sourceRow, "import_inspect_first": checklistCard, "import_checklist_failed": checklistCard })[root.vm.guardKey] || null
    }

    // Onboarding tour anchors (app/viewmodels/guide/import_page.py).
    GuideTarget { key: "import.adapter"; target: adapterRow }
    GuideTarget { key: "import.source"; target: sourceRow }
    GuideTarget { key: "import.inspect"; target: inspectButton }
    GuideTarget { key: "import.checklist"; target: checklistCard }
    GuideTarget { key: "import.start"; target: startImportButton }
    GuideTarget { key: "import.progress"; target: importCard }
}

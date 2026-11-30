import QtQuick
import QtQuick.Layouts
import Theme
import components

// New / Edit Project centered dialog surface (Q5.14, T4).
Rectangle {
    id: root

    required property var vm

    color: "#DCE0E6"

    Card {
        anchors.centerIn: parent
        width: Math.min(580, parent.width - 2 * Theme.sp6)

        Column {
            width: parent.width
            spacing: Theme.sp3

            Column {
                width: parent.width
                spacing: 2
                Text {
                    text: root.vm.isEditMode ? qsTr("Edit project") : qsTr("Create a new project")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsPageTitle
                    font.weight: Font.DemiBold
                }
                Text {
                    text: qsTr("Configure your eye-tracking analysis workspace.")
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                }
            }

            // Project name
            Column {
                width: parent.width
                spacing: 6
                Text {
                    text: qsTr("Project name")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Font.Medium
                }
                Input {
                    width: parent.width
                    enabled: !root.vm.isEditMode
                    placeholderText: qsTr("e.g. Driving_Study_Nov")
                    text: root.vm.projectName
                    onTextChanged: root.vm.projectName = text
                }
            }

            // Description
            Column {
                width: parent.width
                spacing: 6
                Row {
                    spacing: 4
                    Text { text: qsTr("Description"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Font.Medium }
                    Text { text: qsTr("(optional)"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel }
                }
                Input {
                    width: parent.width
                    placeholderText: qsTr("Enter a short description of this project...")
                    text: root.vm.description
                    onTextChanged: root.vm.description = text
                }
            }

            // Device type
            Column {
                width: parent.width
                spacing: 6
                Text {
                    text: qsTr("Device type")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Font.Medium
                }
                GridLayout {
                    width: parent.width
                    columns: 2
                    columnSpacing: Theme.sp3
                    rowSpacing: Theme.sp3

                    RadioCard {
                        Layout.fillWidth: true
                        title: qsTr("Sol Glasses")
                        description: qsTr("Scene video + gaze CSV")
                        checked: root.vm.adapterId === "sol_glasses"
                        onClicked: root.vm.adapterId = "sol_glasses"
                    }
                    RadioCard {
                        Layout.fillWidth: true
                        title: qsTr("AIS Glasses")
                        description: qsTr("AIS Class 4 · with GPS")
                        checked: root.vm.adapterId === "ais_class4"
                        onClicked: root.vm.adapterId = "ais_class4"
                    }
                    RadioCard {
                        Layout.fillWidth: true
                        title: qsTr("MindLink")
                        description: qsTr("AdHawk MindLink · with GPS")
                        checked: root.vm.adapterId === "mindlink"
                        onClicked: root.vm.adapterId = "mindlink"
                    }
                    RadioCard {
                        Layout.fillWidth: true
                        title: qsTr("Auto-detect")
                        description: qsTr("Detect device per subfolder")
                        checked: root.vm.adapterId === "auto"
                        onClicked: root.vm.adapterId = "auto"
                    }
                }
                Text {
                    visible: root.vm.adapterId === "auto"
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: qsTr("Scans subfolders automatically and converts each recording using its detected device adapter.")
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
            }

            // Data source folder
            Column {
                width: parent.width
                spacing: 6
                Text {
                    text: qsTr("Data source folder")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Font.Medium
                }
                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Input {
                        Layout.fillWidth: true
                        placeholderText: qsTr("Select raw recordings parent folder...")
                        text: root.vm.sourceFolder
                        onTextChanged: root.vm.sourceFolder = text
                    }
                    Button {
                        text: qsTr("Browse…")
                        variant: "secondary"
                        size: "sm"
                        onClicked: root.vm.browseSourceFolder()
                    }
                }
                Column {
                    visible: !root.vm.isEditMode
                    width: parent.width
                    spacing: 2
                    Text {
                        width: parent.width
                        wrapMode: Text.WordWrap
                        text: qsTr("New projects are created next to the original recordings and reference the original videos through relative links (nothing is copied).")
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                    Text {
                        visible: root.vm.derivedProjectPath !== ""
                        width: parent.width
                        elide: Text.ElideMiddle
                        text: root.vm.derivedProjectPath
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }
            }

            // Analysis folder (edit existing project only)
            Column {
                visible: root.vm.isEditMode
                width: parent.width
                spacing: 6
                Text {
                    text: qsTr("Analysis folder")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Font.Medium
                }
                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Input {
                        Layout.fillWidth: true
                        placeholderText: qsTr("Select analysis workspace root...")
                        text: root.vm.analysisFolder
                        onTextChanged: root.vm.analysisFolder = text
                    }
                    Button {
                        text: qsTr("Browse…")
                        variant: "secondary"
                        size: "sm"
                        onClicked: root.vm.browseAnalysisFolder()
                    }
                }
                Text {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: qsTr("Results, AOI libraries and statistics are saved here. Raw recordings are never modified.")
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
            }

            Text {
                visible: root.vm.validationText !== ""
                width: parent.width
                wrapMode: Text.WordWrap
                text: root.vm.validationText
                color: Theme.danger
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            }

            Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

            RowLayout {
                width: parent.width
                spacing: Theme.sp2
                Item { Layout.fillWidth: true }
                Button {
                    text: qsTr("Cancel")
                    variant: "ghost"
                    onClicked: root.vm.cancel()
                }
                Button {
                    text: root.vm.isEditMode ? qsTr("Save changes") : qsTr("Create project →")
                    variant: "primary"
                    onClicked: root.vm.submit()
                }
            }
        }
    }
}

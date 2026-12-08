import QtQuick
import QtQuick.Layouts
import QtQuick.Shapes
import Theme
import components

// New / Edit Project centered dialog surface (Q5.14, T4).
Rectangle {
    id: root

    required property var vm
    // Wizard and saved custom devices (CustomImportViewModel); null in tests without it.
    readonly property var customVm: root.vm.customImport !== undefined ? root.vm.customImport : null
    readonly property bool customSelected: root.vm.adapterId.indexOf("custom_") === 0
    property string _menuDeviceId: ""
    property string _menuDeviceName: ""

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

                    // Saved custom devices (X1): Custom badge and a more menu.
                    Repeater {
                        model: root.customVm ? root.customVm.devices : []
                        delegate: RadioCard {
                            id: customCard
                            required property var modelData
                            Layout.fillWidth: true
                            title: modelData.name
                            description: modelData.detail
                            checked: root.vm.adapterId === modelData.id
                            onClicked: root.vm.adapterId = modelData.id

                            Row {
                                anchors.right: parent.right
                                anchors.rightMargin: 8
                                anchors.top: parent.top
                                anchors.topMargin: 8
                                spacing: 4
                                Badge {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: qsTr("Custom")
                                    tone: "warning"
                                }
                                IconButton {
                                    id: moreButton
                                    size: 24
                                    icon: "more"
                                    tooltip: qsTr("Device options")
                                    onClicked: {
                                        root._menuDeviceId = customCard.modelData.id
                                        root._menuDeviceName = customCard.modelData.name
                                        deviceMenu.open()
                                    }
                                    Popover {
                                        id: deviceMenu
                                        align: "right"
                                        width: 180
                                        Column {
                                            width: parent.width
                                            Repeater {
                                                model: [
                                                    { key: "rename", text: qsTr("Rename…"), icon: "edit", danger: false },
                                                    { key: "edit", text: qsTr("Edit mapping…"), icon: "sliders", danger: false },
                                                    { key: "remove", text: qsTr("Remove device"), icon: "trash", danger: true }
                                                ]
                                                delegate: Rectangle {
                                                    required property var modelData
                                                    width: parent.width
                                                    height: 32
                                                    radius: Theme.rSm
                                                    color: menuHover.hovered ? Theme.bgHover : "transparent"
                                                    HoverHandler { id: menuHover }
                                                    TapHandler {
                                                        onTapped: {
                                                            deviceMenu.close()
                                                            root._deviceAction(modelData.key)
                                                        }
                                                    }
                                                    Row {
                                                        x: 10
                                                        anchors.verticalCenter: parent.verticalCenter
                                                        spacing: 8
                                                        Icon {
                                                            name: modelData.icon
                                                            size: 14
                                                            color: modelData.danger ? Theme.danger : Theme.textSecondary
                                                            anchors.verticalCenter: parent.verticalCenter
                                                        }
                                                        Text {
                                                            text: modelData.text
                                                            color: Theme.textPrimary
                                                            font.family: Theme.fontFamily
                                                            font.pixelSize: Theme.fsControl
                                                            anchors.verticalCenter: parent.verticalCenter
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

                    // Entry to the custom import wizard.
                    Rectangle {
                        id: addCard
                        visible: root.customVm !== null && !root.vm.isEditMode
                        Layout.fillWidth: true
                        Layout.preferredHeight: 58
                        radius: Theme.rMd
                        color: addHover.hovered ? Theme.bgHover : "transparent"
                        // Dashed outline (mockup .add-card).
                        Shape {
                            anchors.fill: parent
                            ShapePath {
                                strokeColor: Theme.borderStrong
                                strokeWidth: 1
                                strokeStyle: ShapePath.DashLine
                                dashPattern: [4, 3]
                                fillColor: "transparent"
                                PathRectangle { x: 0.5; y: 0.5; width: addCard.width - 1; height: addCard.height - 1; radius: Theme.rMd }
                            }
                        }
                        HoverHandler { id: addHover; cursorShape: Qt.PointingHandCursor }
                        TapHandler { onTapped: root.customVm.start() }
                        Row {
                            x: 12
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 10
                            Rectangle {
                                width: 28; height: 28; radius: 8
                                color: Theme.bgSubtle
                                anchors.verticalCenter: parent.verticalCenter
                                Icon { anchors.centerIn: parent; name: "plus"; size: 16; color: Theme.textSecondary }
                            }
                            Column {
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: 1
                                Text {
                                    text: qsTr("Add unsupported data")
                                    color: Theme.textPrimary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsLabel
                                    font.weight: Theme.weightSemibold
                                }
                                Text {
                                    text: qsTr("Set up import for another eye tracker")
                                    color: Theme.textSecondary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsCaption
                                }
                            }
                        }
                    }
                }
                RowLayout {
                    visible: root.customSelected
                    width: parent.width
                    spacing: 6
                    Icon {
                        Layout.alignment: Qt.AlignTop
                        Layout.topMargin: 2
                        name: "alert"
                        size: 13
                        color: Theme.warning
                    }
                    Text {
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                        text: qsTr("Custom devices are not officially supported. Check converted data before analysis.")
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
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

            RowLayout {
                visible: root.vm.validationText !== ""
                width: parent.width
                spacing: 6
                Icon {
                    Layout.alignment: Qt.AlignTop
                    Layout.topMargin: 2
                    name: "alert"
                    size: 13
                    color: Theme.danger
                }
                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: root.vm.validationText
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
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

    function _deviceAction(key) {
        if (!root.customVm || root._menuDeviceId === "")
            return
        if (key === "rename") {
            renameInput.text = root._menuDeviceName
            renameDialog.open()
        } else if (key === "edit") {
            root.customVm.editDevice(root._menuDeviceId)
        } else if (key === "remove") {
            removeDialog.open()
        }
    }

    CustomImportDialog {
        vm: root.customVm
    }

    Dialog {
        id: renameDialog
        title: qsTr("Rename device")
        dialogWidth: 440
        onAccepted: root.customVm.renameDevice(root._menuDeviceId, renameInput.text)
        Input {
            id: renameInput
            width: parent.width
            placeholderText: qsTr("Device name")
            onAccepted: if (renameInput.text.trim() !== "") renameDialog.accept()
        }
        footerContent: [
            Button {
                text: qsTr("Cancel")
                variant: "secondary"
                size: "sm"
                onClicked: renameDialog.close()
            },
            Button {
                text: qsTr("Rename")
                variant: "primary"
                size: "sm"
                enabled: renameInput.text.trim() !== ""
                onClicked: renameDialog.accept()
            }
        ]
    }

    Dialog {
        id: removeDialog
        title: qsTr("Remove “%1”?").arg(root._menuDeviceName)
        dialogWidth: 480
        onAccepted: root.customVm.removeDevice(root._menuDeviceId)
        Text {
            width: parent.width
            wrapMode: Text.WordWrap
            text: qsTr("The device is no longer offered when you create a project, and projects that use it cannot import new recordings with it. Recordings already imported stay as they are. The rule file is moved to the deleted folder inside the custom device folder, so it can be restored by hand.")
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
                onClicked: removeDialog.close()
            },
            Button {
                text: qsTr("Remove device")
                variant: "danger"
                size: "sm"
                onClicked: removeDialog.accept()
            }
        ]
    }
}

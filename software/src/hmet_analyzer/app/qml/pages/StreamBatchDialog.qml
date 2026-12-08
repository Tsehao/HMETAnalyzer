import QtQuick
import QtQuick.Layouts
import Theme
import components

// Apply one stream's settings to other recordings with a file-name rule (U2, screen "batch").
// The check only reads files; nothing changes until "Bind N recording(s)".
// StreamBindingViewModel owns every value; this file shows them and sends choices back.
Dialog {
    id: root

    property var binding: null
    readonly property var b: root.binding ? root.binding.batch : ({})
    readonly property bool _busy: b.busy === true
    property bool _vmClosing: false

    title: qsTr("Apply to other recordings · %1").arg(b.roleName || "")
    dialogWidth: 1000
    returnToOrigin: false

    Connections {
        target: root.binding
        ignoreUnknownSignals: true
        function onBatchOpenRequested() { root.open() }
        function onBatchCloseRequested() {
            root._vmClosing = true
            root.close()
            root._vmClosing = false
        }
    }
    onRejected: if (!root._vmClosing && root.binding) root.binding.cancelBatch()

    component Label: Text {
        color: Theme.textPrimary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsLabel
        font.weight: Theme.weightMedium
    }
    component Note: Text {
        color: Theme.textMuted
        wrapMode: Text.WordWrap
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsCaption
    }

    Note {
        width: parent.width
        text: qsTr("Finds the file in each recording by its name and reads it with the same columns, units and time matching. The check only reads files.")
    }

    RowLayout {
        width: parent.width
        spacing: Theme.sp3
        Label { text: qsTr("Data kind") }
        Segmented {
            Layout.preferredWidth: 360
            model: [qsTr("GPS"), qsTr("IMU"), qsTr("External events")]
            currentIndex: Math.min(2, root.b.roleIndex || 0)
            enabled: root.b.busyKind !== "applying"
            onActivated: (index) => root.binding.setBatchRole(index)
        }
        Item { Layout.fillWidth: true }
    }

    // No rule and no binding to start from.
    InlineAlert {
        width: parent.width
        visible: root.b.hasRule !== true && (root.b.emptyText || "") !== ""
        tone: "info"
        text: root.b.emptyText || ""
    }

    Column {
        visible: root.b.hasRule === true
        width: parent.width
        spacing: Theme.sp3

        RowLayout {
            width: parent.width
            spacing: Theme.sp4
            Column {
                spacing: 6
                Label { text: qsTr("Where to look") }
                Segmented {
                    model: [qsTr("Each recording's folder"), qsTr("The data folder")]
                    currentIndex: root.b.baseIndex || 0
                    enabled: !root._busy
                    onActivated: (index) => root.binding.setBatchBase(index)
                }
            }
            Column {
                Layout.fillWidth: true
                spacing: 6
                Label { text: qsTr("File name rule") }
                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Input {
                        Layout.fillWidth: true
                        text: root.b.pattern || ""
                        enabled: !root._busy
                        onTextChanged: if (root.binding && text !== root.b.pattern) root.binding.setBatchPattern(text)
                        onAccepted: root.binding.refreshBatch()
                    }
                    Button {
                        text: qsTr("Search again")
                        icon: "refresh"
                        variant: "secondary"
                        size: "sm"
                        enabled: !root._busy
                        onClicked: root.binding.refreshBatch()
                    }
                }
                Note {
                    width: parent.width
                    text: qsTr("{participant} becomes each recording's participant ID and * matches any characters. ** and .. are not allowed.")
                }
            }
        }

        RowLayout {
            width: parent.width
            spacing: Theme.sp3
            Switch {
                checked: root.b.autoApply === true
                enabled: !root._busy
                onToggled: (value) => root.binding.setBatchAutoApply(value)
            }
            Column {
                Layout.fillWidth: true
                spacing: 2
                Label { text: qsTr("Also apply to recordings imported later") }
                Note {
                    width: parent.width
                    text: qsTr("Only recordings without this data get it. Files that fail the check, overlap too little or have an odd sample rate are skipped; device files and your own choices are never replaced.")
                }
            }
        }

        // Rows: one per recording.
        Rectangle {
            width: parent.width
            height: rowsCol.implicitHeight
            radius: Theme.rSm
            color: Theme.bgSurface
            border.width: 1
            border.color: Theme.borderDefault
            clip: true

            Column {
                id: rowsCol
                width: parent.width

                Rectangle {
                    width: parent.width
                    height: 32
                    color: Theme.bgSubtle
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: Theme.sp3
                        anchors.rightMargin: Theme.sp3
                        spacing: Theme.sp3
                        Item { Layout.preferredWidth: 20 }
                        Repeater {
                            model: [
                                { t: qsTr("Recording"), w: 200 }, { t: qsTr("Participant"), w: 70 },
                                { t: qsTr("Now"), w: 140 }, { t: qsTr("File found"), w: 220 }, { t: qsTr("Check"), w: -1 }
                            ]
                            delegate: Text {
                                required property var modelData
                                Layout.preferredWidth: modelData.w > 0 ? modelData.w : -1
                                Layout.fillWidth: modelData.w < 0
                                text: modelData.t
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                                font.weight: Theme.weightSemibold
                            }
                        }
                    }
                }

                Repeater {
                    model: root.b.rows || []
                    delegate: Rectangle {
                        id: brow
                        required property var modelData
                        required property int index
                        width: rowsCol.width
                        height: Math.max(44, rowLayout.implicitHeight + 12)
                        color: modelData.checked ? Theme.primarySubtle : "transparent"
                        Rectangle { anchors.top: parent.top; width: parent.width; height: 1; color: Theme.borderDefault }
                        RowLayout {
                            id: rowLayout
                            anchors.fill: parent
                            anchors.leftMargin: Theme.sp3
                            anchors.rightMargin: Theme.sp3
                            spacing: Theme.sp3
                            Checkbox {
                                Layout.preferredWidth: 20
                                checked: brow.modelData.checked
                                enabled: brow.modelData.enabled
                                onToggled: (value) => root.binding.setBatchRowChecked(brow.index, value)
                            }
                            Text {
                                Layout.preferredWidth: 200
                                text: brow.modelData.name
                                elide: Text.ElideRight
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                                font.weight: Theme.weightSemibold
                            }
                            Text {
                                Layout.preferredWidth: 70
                                text: brow.modelData.participant
                                color: Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                            }
                            RowLayout {
                                Layout.preferredWidth: 140
                                spacing: 5
                                Icon {
                                    visible: brow.modelData.currentStatus === "broken"
                                    name: "alert"
                                    size: 13
                                    color: Theme.danger
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: brow.modelData.currentText
                                    elide: Text.ElideRight
                                    color: brow.modelData.currentStatus === "broken" ? Theme.textPrimary : Theme.textSecondary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsLabel
                                }
                            }
                            Item {
                                Layout.preferredWidth: 220
                                implicitHeight: 30
                                Select {
                                    anchors.fill: parent
                                    visible: brow.modelData.files.length > 1
                                    size: "sm"
                                    model: brow.modelData.files
                                    currentIndex: brow.modelData.fileIndex
                                    enabled: !root._busy
                                    onActivated: (option) => root.binding.setBatchRowFile(brow.index, option)
                                }
                                Text {
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: parent.width
                                    visible: brow.modelData.files.length <= 1 && brow.modelData.found
                                    text: brow.modelData.fileText
                                    elide: Text.ElideMiddle
                                    color: Theme.textSecondary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsCaption
                                }
                                Row {
                                    anchors.verticalCenter: parent.verticalCenter
                                    visible: !brow.modelData.found
                                    spacing: Theme.sp2
                                    Text { anchors.verticalCenter: parent.verticalCenter; text: qsTr("Not found"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                                    Button {
                                        text: qsTr("Choose…")
                                        variant: "ghost"
                                        size: "sm"
                                        enabled: !root._busy
                                        onClicked: root.binding.browseBatchRow(brow.index)
                                    }
                                }
                            }
                            Row {
                                Layout.fillWidth: true
                                spacing: Theme.sp2
                                Badge { anchors.verticalCenter: parent.verticalCenter; visible: brow.modelData.badge !== ""; text: brow.modelData.badge; tone: brow.modelData.tone }
                                Text {
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: parent.width - 90
                                    text: brow.modelData.sub
                                    wrapMode: Text.WordWrap
                                    maximumLineCount: 2
                                    elide: Text.ElideRight
                                    color: Theme.textMuted
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsCaption
                                }
                            }
                        }
                    }
                }
            }
        }

        RowLayout {
            width: parent.width
            spacing: Theme.sp3
            Text {
                text: root.b.busyKind === "checking" ? (root.b.progressText || "") : (root.b.summary || "")
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            }
            Item { Layout.fillWidth: true }
            Note {
                text: qsTr("Only recordings with no file or a missing file are ticked. Tick others yourself to replace their file.")
            }
        }
        ProgressBar {
            width: parent.width
            visible: root._busy
            indeterminate: true
        }
    }

    InlineAlert {
        width: parent.width
        visible: (root.b.error || "") !== ""
        tone: "danger"
        text: root.b.error || ""
    }
    InlineAlert {
        width: parent.width
        visible: (root.b.result || "") !== ""
        tone: "info"
        text: root.b.result || ""
    }

    footerContent: [
        Button {
            text: qsTr("Close")
            variant: "secondary"
            size: "sm"
            onClicked: root.close()
        },
        Button {
            visible: root.b.hasRule === true
            text: qsTr("Save rule only")
            variant: "ghost"
            size: "sm"
            enabled: !root._busy && (root.b.pattern || "") !== ""
            onClicked: root.binding.saveRuleOnly()
        },
        Button {
            visible: root.b.hasRule === true
            text: root.b.busyKind === "applying" ? qsTr("Binding…") : (root.b.applyText || "")
            size: "sm"
            enabled: root.b.canApply === true
            onClicked: root.binding.applyBatch()
        }
    ]
}

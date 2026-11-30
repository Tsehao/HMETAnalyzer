import QtQuick
import QtQuick.Controls.Basic as QQC
import QtQuick.Layouts
import Theme
import components

// Import review: read-only inventory, then in-place progress and result.
Rectangle {
    id: root

    required property var vm

    readonly property int colStatus: 92
    readonly property int colDevice: 108
    readonly property int colOptional: 104
    readonly property int colNote: 128

    color: Theme.bgCanvas
    border.width: 1
    border.color: Theme.borderDefault

    component SummaryField: ColumnLayout {
        id: field
        property string label: ""
        property string value: ""
        property string detail: ""
        spacing: 2

        Text {
            text: field.label
            color: Theme.textMuted
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
        }
        Text {
            Layout.fillWidth: true
            text: field.value
            elide: Text.ElideMiddle
            color: Theme.textPrimary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Font.DemiBold

            HoverHandler { id: fieldHover }
            QQC.ToolTip.visible: fieldHover.hovered && field.detail !== ""
            QQC.ToolTip.text: field.detail
            QQC.ToolTip.delay: 400
        }
    }

    component HeaderCell: Text {
        color: Theme.textSecondary
        verticalAlignment: Text.AlignVCenter
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsCaption
        font.weight: Font.DemiBold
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
                        text: qsTr("Import check")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCardTitle
                        font.weight: Font.DemiBold
                    }
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("Review the discovered data groups and their status, then start the import")
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                    }
                }
                IconButton {
                    icon: "x"
                    tooltip: qsTr("Close")
                    enabled: root.vm.canClose
                    onClicked: root.vm.close()
                }
            }
        }

        // Project, folder, device and counts
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 76
            radius: Theme.rLg
            color: Theme.bgSurface
            border.width: 1
            border.color: Theme.borderDefault

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: Theme.sp4
                anchors.rightMargin: Theme.sp4
                anchors.topMargin: Theme.sp3
                anchors.bottomMargin: Theme.sp3
                spacing: Theme.sp6

                SummaryField {
                    Layout.fillWidth: true
                    Layout.preferredWidth: 2
                    label: qsTr("Project name")
                    value: root.vm.projectName
                }
                SummaryField {
                    Layout.fillWidth: true
                    Layout.preferredWidth: 3
                    label: qsTr("Folder")
                    value: root.vm.folderText
                    detail: root.vm.folderFull
                }
                SummaryField {
                    Layout.fillWidth: true
                    Layout.preferredWidth: 2
                    label: qsTr("Device type")
                    value: root.vm.deviceName
                    detail: root.vm.deviceDetail
                }
                Rectangle {
                    Layout.preferredWidth: 1
                    Layout.fillHeight: true
                    color: Theme.borderDefault
                }
                Repeater {
                    model: [
                        { label: qsTr("Found"), value: root.vm.totalCount, tone: Theme.textPrimary },
                        { label: qsTr("Importable"), value: root.vm.eligibleCount, tone: Theme.success },
                        { label: qsTr("Blocked"), value: root.vm.blockedCount, tone: root.vm.blockedCount > 0 ? Theme.danger : Theme.textMuted }
                    ]
                    delegate: ColumnLayout {
                        required property var modelData
                        spacing: 0
                        Text {
                            Layout.alignment: Qt.AlignHCenter
                            text: modelData.value
                            color: modelData.tone
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCardTitle
                            font.weight: Font.DemiBold
                            font.features: { "tnum": 1 }
                        }
                        Text {
                            Layout.alignment: Qt.AlignHCenter
                            text: modelData.label
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }
                }
            }
        }

        // Group list
        Rectangle {
            Layout.fillWidth: true
            Layout.fillHeight: true
            radius: Theme.rLg
            color: Theme.bgSurface
            border.width: 1
            border.color: Theme.borderDefault
            clip: true

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 1
                spacing: 0

                Rectangle {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 36
                    color: Theme.bgSubtle
                    topLeftRadius: Theme.rLg
                    topRightRadius: Theme.rLg

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: Theme.sp4
                        anchors.rightMargin: Theme.sp4
                        spacing: Theme.sp3
                        HeaderCell { Layout.preferredWidth: root.colStatus; text: qsTr("Status") }
                        HeaderCell { Layout.fillWidth: true; Layout.preferredWidth: 3; text: qsTr("Data group") }
                        HeaderCell { Layout.preferredWidth: root.colDevice; text: qsTr("Device") }
                        HeaderCell { Layout.fillWidth: true; Layout.preferredWidth: 4; text: qsTr("Required files") }
                        HeaderCell { Layout.preferredWidth: root.colOptional; text: qsTr("Optional files") }
                        HeaderCell { Layout.preferredWidth: root.colNote; text: qsTr("Notes") }
                    }
                }

                ListView {
                    id: groupList
                    objectName: "importReviewList"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    boundsBehavior: Flickable.StopAtBounds
                    model: root.vm.rows

                    delegate: Rectangle {
                        id: groupRow
                        required property var modelData
                        required property int index
                        width: groupList.width
                        height: 44
                        color: rowHover.hovered ? Theme.bgHover : "transparent"
                        Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

                        HoverHandler { id: rowHover }

                        Rectangle {
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.bottom: parent.bottom
                            height: 1
                            color: Theme.borderDefault
                            visible: groupRow.index < groupList.count - 1
                        }

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: Theme.sp4
                            anchors.rightMargin: Theme.sp4
                            spacing: Theme.sp3

                            Item {
                                Layout.preferredWidth: root.colStatus
                                Layout.preferredHeight: 22
                                Badge {
                                    text: groupRow.modelData.status
                                    tone: groupRow.modelData.tone
                                }
                            }
                            Text {
                                Layout.fillWidth: true
                                Layout.preferredWidth: 3
                                text: groupRow.modelData.name
                                elide: Text.ElideMiddle
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                                font.weight: Font.Medium
                            }
                            Text {
                                Layout.preferredWidth: root.colDevice
                                text: groupRow.modelData.device || "—"
                                elide: Text.ElideRight
                                color: groupRow.modelData.deviceTone === "danger" ? Theme.danger : Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                            }
                            Text {
                                id: requiredText
                                Layout.fillWidth: true
                                Layout.preferredWidth: 4
                                text: groupRow.modelData.requiredText
                                elide: Text.ElideRight
                                color: groupRow.modelData.requiredTone === "danger" ? Theme.danger
                                    : groupRow.modelData.requiredTone === "success" ? Theme.success
                                    : Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel

                                HoverHandler { id: requiredHover }
                                QQC.ToolTip.visible: requiredHover.hovered && groupRow.modelData.requiredDetail !== ""
                                QQC.ToolTip.text: groupRow.modelData.requiredDetail
                                QQC.ToolTip.delay: 400
                            }
                            Text {
                                Layout.preferredWidth: root.colOptional
                                text: groupRow.modelData.optionalText
                                elide: Text.ElideRight
                                color: Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel

                                HoverHandler { id: optionalHover }
                                QQC.ToolTip.visible: optionalHover.hovered && groupRow.modelData.optionalDetail !== ""
                                QQC.ToolTip.text: groupRow.modelData.optionalDetail
                                QQC.ToolTip.delay: 400
                            }
                            Text {
                                Layout.preferredWidth: root.colNote
                                text: groupRow.modelData.note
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

        // Review callout, or live progress and result
        Item {
            Layout.fillWidth: true
            Layout.preferredHeight: reviewAlert.height
            visible: root.vm.phase === "review"
            InlineAlert {
                id: reviewAlert
                width: parent.width
                tone: root.vm.eligibleCount > 0 ? "info" : "warning"
                text: root.vm.calloutText
            }
        }

        ColumnLayout {
            Layout.fillWidth: true
            visible: root.vm.phase === "running"
            spacing: Theme.sp2

            RowLayout {
                Layout.fillWidth: true
                Text {
                    Layout.fillWidth: true
                    text: root.vm.statusText
                    elide: Text.ElideMiddle
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                }
                Text {
                    visible: !root.vm.indeterminate
                    text: root.vm.progressText
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Font.DemiBold
                    font.features: { "tnum": 1 }
                }
            }
            ProgressBar {
                Layout.fillWidth: true
                Layout.preferredHeight: 6
                value: root.vm.progress
                indeterminate: root.vm.indeterminate
            }
        }

        Item {
            Layout.fillWidth: true
            Layout.preferredHeight: resultAlert.height
            visible: root.vm.phase === "finished"
            InlineAlert {
                id: resultAlert
                width: parent.width
                tone: root.vm.success ? "success" : "danger"
                text: root.vm.statusText
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp2

            Item { Layout.fillWidth: true }
            Button {
                text: root.vm.closeText
                variant: "secondary"
                enabled: root.vm.canClose
                onClicked: root.vm.close()
            }
            Button {
                visible: root.vm.phase !== "finished"
                text: root.vm.eligibleCount > 0 ? qsTr("Import %n group(s)", "", root.vm.eligibleCount) : qsTr("Confirm")
                variant: "primary"
                loading: root.vm.phase === "running"
                enabled: root.vm.canConfirm
                onClicked: root.vm.confirm()
            }
        }
    }
}

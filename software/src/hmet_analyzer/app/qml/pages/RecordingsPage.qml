import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components
import "templates"

// Imported Recordings page (Q5.11, T3 FormPage + 440 px detail Drawer).
Item {
    id: root

    required property var vm

    FormPage {
        anchors.fill: parent
        title: qsTr("Recordings")
        subtitle: qsTr("Imported gaze and scene recordings in this project")
        maxContentWidth: 1120

        headerActions: [
            Badge {
                id: countBadge
                text: root.vm.filteredCount + " / " + root.vm.totalCount
                tone: "info"
            },
            // Trash (N) gets one spring bump each time the count rises (checklist 3.1). The Button
            // owns its scale for the press feel, so the bump scales this wrapper instead.
            Item {
                id: trashSlot
                implicitWidth: trashButton.implicitWidth
                implicitHeight: trashButton.implicitHeight

                transform: Scale {
                    id: trashBumpScale
                    origin.x: trashSlot.width / 2
                    origin.y: trashSlot.height / 2
                }

                Button {
                    id: trashButton
                    anchors.fill: parent
                    text: qsTr("Trash") + " (" + root.vm.trashCount + ")"
                    variant: "secondary"
                    size: "sm"
                    onClicked: root.vm.openTrash()
                }
            }
        ]

        Card {
            width: parent.width

            Column {
                width: parent.width
                spacing: Theme.sp3

                RowLayout {
                    width: parent.width
                    spacing: Theme.sp3

                    Input {
                        id: filterInput
                        Layout.fillWidth: true
                        placeholderText: qsTr("Filter by recording name, ID, adapter, or status...")
                        text: root.vm.filterText
                        onTextChanged: root.vm.filterText = text
                    }
                }

                Table {
                    id: recordTable
                    width: parent.width
                    height: 460
                    model: root.vm.tableModel
                    currentRow: root.vm.selectedRow
                    columnWidths: [230, 104, 110, 190, 120]
                    emptyText: qsTr("No recordings match the current filter")
                    onRowClicked: function(row) {
                        // The drawer's title starts from this row's name (falls back to the slide
                        // when the row is not fully in view). The row already shown does not replay it.
                        if (!(detailDrawer.opened && row === root.vm.selectedRow))
                            detailDrawer.titleFrom(recordTable, recordTable.rowTextRect(row))
                        root.vm.selectRow(row)
                    }
                }
            }
        }
    }

    Drawer {
        id: detailDrawer
        visible: root.vm.drawerOpen
        title: root.vm.selectedRecording.name || qsTr("Recording Details")
        onClosed: root.vm.closeDrawer()

        Column {
            width: parent.width
            spacing: Theme.sp3

            RowLayout {
                width: parent.width
                Text { Layout.preferredWidth: 112; text: qsTr("Recording ID"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                Text { Layout.fillWidth: true; text: root.vm.selectedRecording.recording_id || "—"; elide: Text.ElideMiddle; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel }
            }
            RowLayout {
                width: parent.width
                Text { Layout.preferredWidth: 112; text: qsTr("Status"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                Text { Layout.fillWidth: true; text: root.vm.selectedRecording.status || "—"; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel }
            }
            RowLayout {
                width: parent.width
                Text { Layout.preferredWidth: 112; text: qsTr("Adapter"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                Text { Layout.fillWidth: true; text: root.vm.selectedRecording.adapter_id || "—"; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel }
            }
            RowLayout {
                width: parent.width
                Text { Layout.preferredWidth: 112; text: qsTr("Created (UTC)"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                Text { Layout.fillWidth: true; text: root.vm.selectedRecording.created_at_utc || "—"; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel }
            }
            RowLayout {
                width: parent.width
                Text { Layout.preferredWidth: 112; text: qsTr("Gaze samples"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                Text { Layout.fillWidth: true; text: root.vm.selectedRecording.gaze_rows || "—"; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel }
            }
            RowLayout {
                width: parent.width
                Text { Layout.preferredWidth: 112; text: qsTr("Scene frames"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                Text { Layout.fillWidth: true; text: root.vm.selectedRecording.scene_frames || "—"; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel }
            }

            Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

            RowLayout {
                width: parent.width
                Item { Layout.fillWidth: true }
                Button {
                    text: qsTr("Delete recording")
                    variant: "danger-outline"
                    size: "sm"
                    onClicked: root.vm.deleteSelected()
                }
            }
        }
    }

    Drawer {
        id: trashDrawer
        visible: root.vm.trashOpen
        title: qsTr("Project trash")
        onClosed: root.vm.closeTrash()

        Column {
            width: parent.width
            spacing: Theme.sp3

            Text {
                width: parent.width
                wrapMode: Text.WordWrap
                text: qsTr("Restoring returns the recording and its analysis results to this project.")
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            }

            RowLayout {
                width: parent.width
                visible: root.vm.trashError !== ""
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
                    text: root.vm.trashError
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
            }

            Text {
                width: parent.width
                visible: root.vm.trashCount === 0 && root.vm.trashError === ""
                text: qsTr("No recordings in trash")
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
            }

            KeyedColumn {
                id: trashList
                width: parent.width
                visible: height > 0
                rowSpacing: Theme.sp3
                rows: root.vm.trashItems
                keyField: "trashId"

                delegate: Rectangle {
                    id: trashRow
                    required property var modelData

                    width: trashList.width
                    height: trashRowLayout.implicitHeight + 2 * Theme.sp3
                    radius: Theme.rMd
                    color: Theme.bgSurface
                    border.width: 1
                    border.color: Theme.borderDefault

                    RowLayout {
                        id: trashRowLayout
                        anchors.fill: parent
                        anchors.margins: Theme.sp3
                        spacing: Theme.sp3

                        Column {
                            Layout.fillWidth: true
                            spacing: 2

                            Text {
                                width: parent.width
                                text: trashRow.modelData.name
                                elide: Text.ElideMiddle
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                            }
                            Text {
                                width: parent.width
                                text: trashRow.modelData.trashedAt + " UTC · " + trashRow.modelData.size
                                elide: Text.ElideRight
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                            }
                            RowLayout {
                                width: parent.width
                                visible: trashRow.modelData.reason !== ""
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
                                    text: trashRow.modelData.reason
                                    color: Theme.textPrimary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsCaption
                                }
                            }
                        }

                        Button {
                            text: qsTr("Restore")
                            variant: "secondary"
                            size: "sm"
                            enabled: trashRow.modelData.canRestore && root.vm.restoringTrashId === ""
                            loading: root.vm.restoringTrashId === trashRow.modelData.trashId
                            onClicked: root.vm.restoreTrashItem(trashList.indexOfKey(trashRow.modelData.trashId))
                        }
                    }
                }
            }
        }
    }

    // Spring bump on Trash (N) when the count rises. Durations are zero under reduceMotion, so the
    // changed count alone is the static feedback there.
    property int _trashCountSeen: 0
    Component.onCompleted: _trashCountSeen = root.vm.trashCount

    Connections {
        target: root.vm
        function onTrashChanged() {
            const count = root.vm.trashCount
            if (count > root._trashCountSeen && root.visible)
                trashBump.restart()
            root._trashCountSeen = count
        }
    }

    SequentialAnimation {
        id: trashBump
        NumberAnimation {
            target: trashBumpScale; properties: "xScale,yScale"; to: 1.12
            duration: Theme.dur(Theme.motion.fast); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
        NumberAnimation {
            target: trashBumpScale; properties: "xScale,yScale"; to: 1
            duration: Theme.dur(Theme.motion.base); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.spring
        }
    }

    // Onboarding tour anchors (app/viewmodels/guide/recordings.py).
    GuideTarget { key: "recordings.filter"; target: filterInput }
    GuideTarget { key: "recordings.count"; target: countBadge }
    GuideTarget { key: "recordings.list"; target: recordTable }
    GuideTarget { key: "recordings.trash"; target: trashButton }
}

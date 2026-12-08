import QtQuick
import QtQuick.Layouts
import Theme
import components
import "templates"

// Project Selection page (Q5.14, T3 FormPage).
Item {
    id: root

    required property var vm

    FormPage {
        anchors.fill: parent
        title: qsTr("Projects")
        subtitle: qsTr("Switch between projects in this workspace or create a new one")
        maxContentWidth: 1020

        headerActions: [
            Button {
                text: qsTr("Open other…")
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.openOtherProject()
            },
            Button {
                text: qsTr("+ New project")
                variant: "primary"
                size: "sm"
                onClicked: root.vm.createNewProject()
            }
        ]

        Card {
            width: parent.width

            Column {
                width: parent.width
                spacing: Theme.sp3

                Table {
                    id: projectTable
                    width: parent.width
                    height: 360
                    model: root.vm.tableModel
                    currentRow: root.vm.selectedRow
                    columnWidths: [240, 220, 120]
                    emptyText: qsTr("No projects found in workspace")
                    onRowClicked: function(row) { root.vm.selectRow(row) }
                }

                RowLayout {
                    width: parent.width
                    spacing: Theme.sp2
                    Item { Layout.fillWidth: true }
                    Button {
                        id: deleteProjectButton
                        text: qsTr("Delete")
                        variant: "danger-outline"
                        size: "sm"
                        blocked: root.vm.selectionBlocked
                        // Deleting removes the project folder for good: ask first (the dialog grows
                        // from this button). With no selection the VM shows its guard hint instead.
                        onClicked: root.vm.selectionBlocked ? root.vm.deleteSelected() : deleteDialog.openFrom(deleteProjectButton)
                    }
                    Button {
                        text: qsTr("Edit")
                        variant: "secondary"
                        size: "sm"
                        blocked: root.vm.selectionBlocked
                        onClicked: root.vm.editSelected()
                    }
                    Button {
                        text: qsTr("Open project")
                        variant: "primary"
                        size: "sm"
                        blocked: root.vm.selectionBlocked
                        onClicked: root.vm.openSelected()
                    }
                }
            }
        }
    }

    GuardHint {
        vm: root.vm
        target: projectTable
    }

    Dialog {
        id: deleteDialog
        objectName: "deleteProjectDialog"
        title: qsTr("Delete project “%1”?").arg(root.vm.selectedProjectName)
        dialogWidth: 520
        onAccepted: root.vm.deleteSelected()

        Text {
            width: parent.width
            wrapMode: Text.WordWrap
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            lineHeight: Theme.lhNormal
            color: Theme.textSecondary
            text: qsTr("This permanently deletes the project folder in the workspace, including its imported data and analysis results. Source folders outside the workspace are not touched. This can't be undone.")
        }
        Text {
            visible: root.vm.selectedProjectPath !== ""
            width: parent.width
            elide: Text.ElideMiddle
            font.family: Theme.fontMono
            font.pixelSize: Theme.fsCaption
            color: Theme.textMuted
            text: root.vm.selectedProjectPath
        }
        footerContent: [
            Button { text: qsTr("Cancel"); variant: "secondary"; onClicked: deleteDialog.close() },
            Button { objectName: "confirmDeleteProject"; text: qsTr("Delete project"); variant: "danger"; icon: "trash"; onClicked: deleteDialog.accept() }
        ]
    }
}

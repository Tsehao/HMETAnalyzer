import QtQuick
import QtQuick.Layouts
import Theme
import components

// T1 Workbench template (UI_REDESIGN_PLAN section 5, mockup .workbench):
// Header row (title, subtitle, optional tabs, header actions) + 3-column body:
//   Records (216 px) | Stage (flex) | Inspector (320 px, scrollable + pinned main action).
Rectangle {
    id: root

    property string title: ""
    property string subtitle: ""
    property alias headerTabs: headerTabsSlot.data
    property alias headerActions: headerActionsSlot.data
    property alias records: recordsSlot.data
    property alias stage: stageSlot.data
    property alias inspector: inspectorSlot.data
    property alias inspectorFooter: inspectorFooterSlot.data
    property bool showRecords: true
    property int recordsWidth: Theme.recordsW
    property int inspectorWidth: Theme.inspectorW
    // Height the inspector sections can use before the inspector scrolls.
    readonly property real inspectorAvailableHeight: Math.max(0, inspectorFlick.height - 2 * Theme.sp4)

    color: Theme.bgCanvas

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        // Page header bar
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: Math.max(60, headerRow.implicitHeight + 2 * Theme.sp3)
            color: Theme.bgSurface

            RowLayout {
                id: headerRow
                anchors.fill: parent
                anchors.leftMargin: Theme.sp6
                anchors.rightMargin: Theme.sp6
                anchors.topMargin: Theme.sp3
                anchors.bottomMargin: Theme.sp3
                spacing: Theme.sp4

                Column {
                    Layout.alignment: Qt.AlignVCenter
                    Layout.fillWidth: true
                    Layout.minimumWidth: 120
                    spacing: 2
                    Text {
                        width: parent.width
                        text: root.title
                        elide: Text.ElideRight
                        color: Theme.textPrimary
                        font.family: Theme.fontDisplay
                        font.pixelSize: Theme.fsPageTitle
                        font.weight: Theme.weightPageTitle
                        font.letterSpacing: Theme.trackingPageTitle
                    }
                    Text {
                        visible: root.subtitle !== ""
                        width: parent.width
                        text: root.subtitle
                        elide: Text.ElideRight
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsHelper
                    }
                }

                Item {
                    id: headerTabsSlot
                    visible: children.length > 0
                    Layout.alignment: Qt.AlignVCenter
                    implicitWidth: childrenRect.width
                    implicitHeight: childrenRect.height
                }

                Row {
                    id: headerActionsSlot
                    Layout.alignment: Qt.AlignVCenter
                    spacing: Theme.sp2
                }
            }

            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Theme.borderDefault
            }
        }

        // Three-column body
        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 0

            // Left: Records column
            Rectangle {
                visible: root.showRecords
                Layout.preferredWidth: root.recordsWidth
                Layout.fillHeight: true
                color: Theme.bgSurface

                Item {
                    id: recordsSlot
                    anchors.fill: parent
                }

                Rectangle {
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    anchors.right: parent.right
                    width: 1
                    color: Theme.borderDefault
                }
            }

            // Center: Stage
            Item {
                Layout.fillWidth: true
                Layout.fillHeight: true

                Item {
                    id: stageSlot
                    anchors.fill: parent
                    anchors.margins: Theme.sp4
                }
            }

            // Right: Inspector (scrollable body + pinned bottom action)
            Rectangle {
                Layout.preferredWidth: root.inspectorWidth
                Layout.fillHeight: true
                color: Theme.bgSurface

                Rectangle {
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    anchors.left: parent.left
                    width: 1
                    color: Theme.borderDefault
                }

                ColumnLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 1
                    spacing: 0

                    Flickable {
                        id: inspectorFlick
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        contentWidth: width
                        contentHeight: inspectorCol.implicitHeight + 2 * Theme.sp4
                        boundsBehavior: Flickable.StopAtBounds

                        Column {
                            id: inspectorCol
                            x: Theme.sp4
                            y: Theme.sp4
                            width: parent.width - 2 * Theme.sp4
                            spacing: Theme.sp4

                            Column {
                                id: inspectorSlot
                                width: parent.width
                                spacing: Theme.sp4
                            }
                        }
                    }

                    Rectangle {
                        visible: inspectorFooterSlot.children.length > 0
                        Layout.fillWidth: true
                        height: 1
                        color: Theme.borderDefault
                    }

                    Item {
                        id: inspectorFooterSlot
                        visible: children.length > 0
                        Layout.fillWidth: true
                        implicitHeight: childrenRect.height + 2 * Theme.sp3
                    }
                }
            }
        }
    }
}

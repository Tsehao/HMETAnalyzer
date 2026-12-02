import QtQuick
import QtQuick.Layouts
import Theme
import components

// T1 Workbench template (UI_REDESIGN_PLAN section 5, mockup .workbench):
// Header row (title, subtitle, optional tabs, header actions) + 3-column body:
//   Records (216 px) | Stage (flex) | Inspector (320 px, scrollable + pinned main action).
// Inspector zones, top to bottom:
//   inspector          content and information (lists, results, hints), stacked downwards
//   inspectorControls  parameters and buttons, kept at the bottom and stacked upwards
//   inspectorFooter    pinned main action
// The controls and the footer share a light grey tray, so settings read apart from the
// information above. Pages lay the tray out densely: size "sm" controls,
// controlSpacing between fields, controlLabelGap between a label and its control.
// When everything fits, the controls sit on the bottom edge and the gap between the
// zones is spare room: a page lets its main list fill it with inspectorTopRoom.
// When it does not fit, the whole inspector scrolls.
Rectangle {
    id: root

    property string title: ""
    property string subtitle: ""
    property alias headerTabs: headerTabsSlot.data
    property alias headerActions: headerActionsSlot.data
    property alias records: recordsSlot.data
    property alias stage: stageSlot.data
    property alias inspector: inspectorSlot.data
    property alias inspectorControls: inspectorControlsSlot.data
    property alias inspectorFooter: inspectorFooterSlot.data
    property bool showRecords: true
    property int recordsWidth: Theme.recordsW
    property int inspectorWidth: Theme.inspectorW
    // Height the inspector sections can use before the inspector scrolls.
    readonly property real inspectorAvailableHeight: Math.max(0, inspectorFlick.height - 2 * Theme.sp4)
    // Spacing for the information zone and for the denser controls tray.
    readonly property int inspectorSpacing: Theme.sp3
    readonly property int controlSpacing: 6
    readonly property int controlLabelGap: 2
    readonly property int trayPadding: Theme.sp2
    readonly property bool hasInspectorControls: inspectorControlsSlot.hasItems
    // Height the top zone can fill before the controls would have to move down.
    readonly property real inspectorTopRoom: Math.max(0, inspectorFlick.height - Theme.sp4 - inspectorFlick.controlsBlock)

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

                Row {
                    id: headerActionsSlot
                    Layout.alignment: Qt.AlignVCenter
                    spacing: Theme.sp2
                }

                // Last, against the right edge: pages that share one switch
                // (the Epoch pages) then show it in the same place.
                Item {
                    id: headerTabsSlot
                    visible: children.length > 0
                    Layout.alignment: Qt.AlignVCenter
                    implicitWidth: childrenRect.width
                    implicitHeight: childrenRect.height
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

                // The controls tray continues behind the footer.
                Rectangle {
                    visible: inspectorControlsSlot.hasItems && inspectorFooterSlot.visible
                    anchors.left: parent.left
                    anchors.leftMargin: 1
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    height: inspectorFooterSlot.height
                    color: Theme.bgSubtle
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
                        // Top zone, then the controls on the bottom edge (or right below
                        // the top zone when the two do not fit together).
                        readonly property real controlsBlock: inspectorControlsSlot.hasItems
                            ? Theme.sp3 + 2 * root.trayPadding + inspectorControlsSlot.height : Theme.sp4
                        contentHeight: Math.max(height, Theme.sp4 + inspectorSlot.height + controlsBlock)
                        boundsBehavior: Flickable.StopAtBounds

                        Column {
                            id: inspectorSlot
                            readonly property bool hasItems: {
                                for (let i = 0; i < children.length; ++i)
                                    if (children[i].visible) return true
                                return false
                            }
                            x: Theme.sp4
                            y: Theme.sp4
                            width: parent.width - 2 * Theme.sp4
                            spacing: root.inspectorSpacing
                        }

                        // Controls tray: grey from its top rule down to the footer.
                        Rectangle {
                            visible: inspectorControlsSlot.hasItems
                            x: 0
                            width: parent.width
                            y: inspectorControlsSlot.y - root.trayPadding
                            height: inspectorFlick.contentHeight - y
                            color: Theme.bgSubtle
                            Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }
                        }

                        Column {
                            id: inspectorControlsSlot
                            readonly property bool hasItems: {
                                for (let i = 0; i < children.length; ++i)
                                    if (children[i].visible) return true
                                return false
                            }
                            x: Theme.sp4
                            y: inspectorFlick.contentHeight - root.trayPadding - height
                            width: parent.width - 2 * Theme.sp4
                            spacing: Theme.sp2
                        }
                    }

                    Rectangle {
                        // The tray runs on into the footer, so no rule between them.
                        visible: inspectorFooterSlot.children.length > 0 && !inspectorControlsSlot.hasItems
                        Layout.fillWidth: true
                        height: 1
                        color: Theme.borderDefault
                    }

                    Item {
                        id: inspectorFooterSlot
                        visible: children.length > 0
                        Layout.fillWidth: true
                        // Pages place their footer content at y: Theme.sp2; under a controls
                        // tray the footer is as dense as the tray.
                        implicitHeight: childrenRect.height + 2 * (inspectorControlsSlot.hasItems ? Theme.sp2 : Theme.sp3)
                    }
                }
            }
        }
    }
}

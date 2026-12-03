import QtQuick
import QtQuick.Layouts
import Theme
import components

// T3 Form template (header + centered max-960 scrollable body + optional right drawer).
Rectangle {
    id: root

    property string title: ""
    property string subtitle: ""
    property int maxContentWidth: 960
    property bool alignLeft: false
    readonly property real viewportHeight: Math.max(0, formFlick.height - 2 * Theme.sp5)
    // fitViewport: the body is exactly the window's height and does not scroll; the page
    // scrolls its own parts (Settings keeps its category rail still and scrolls the content).
    property bool fitViewport: false
    // Body height in fitViewport mode: from the top gap to 8 px above the window's bottom.
    readonly property real fitHeight: Math.max(0, formFlick.height - Theme.sp5 - Theme.sp2)
    property alias headerActions: headerActionsSlot.data
    property alias drawer: drawerSlot.data
    default property alias content: bodyCol.data

    color: Theme.bgCanvas

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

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
                    spacing: 2
                    Text {
                        text: root.title
                        color: Theme.textPrimary
                        font.family: Theme.fontDisplay
                        font.pixelSize: Theme.fsPageTitle
                        font.weight: Theme.weightPageTitle
                        font.letterSpacing: Theme.trackingPageTitle
                    }
                    Text {
                        visible: root.subtitle !== ""
                        text: root.subtitle
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsHelper
                        lineHeight: Theme.lhNormal
                    }
                }

                Item { Layout.fillWidth: true }

                Row {
                    id: headerActionsSlot
                    Layout.alignment: Qt.AlignVCenter
                    spacing: Theme.sp3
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

        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true

            Flickable {
                id: formFlick
                anchors.fill: parent
                clip: true
                contentWidth: width
                contentHeight: root.fitViewport ? height : bodyCol.implicitHeight + 2 * Theme.sp6
                interactive: !root.fitViewport
                boundsBehavior: Flickable.StopAtBounds

                Column {
                    id: bodyCol
                    readonly property real availW: Math.max(320, parent.width - 2 * Theme.sp6)
                    readonly property real targetW: root.maxContentWidth > 0 ? Math.min(root.maxContentWidth, availW) : availW
                    x: root.alignLeft ? Theme.sp6 : (parent.width - targetW) / 2
                    y: Theme.sp5
                    width: targetW
                    spacing: Theme.sp4
                }
            }

            Item {
                id: drawerSlot
                anchors.fill: parent
            }
        }
    }
}

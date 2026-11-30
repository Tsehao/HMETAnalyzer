import QtQuick
import QtQuick.Layouts
import Theme
import components

// T2 Dashboard template (header + optional sub-bar + scrollable dashboard body).
Rectangle {
    id: root

    property string title: ""
    property string subtitle: ""
    property alias headerSub: headerSubSlot.data
    property alias headerActions: headerActionsSlot.data
    default property alias content: bodyCol.data
    readonly property real viewportHeight: Math.max(0, bodyFlick.height - 2 * Theme.sp5)

    color: Theme.bgCanvas

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        Rectangle {
            Layout.fillWidth: true
            implicitHeight: headerCol.implicitHeight + 2 * Theme.sp3
            color: Theme.bgSurface

            ColumnLayout {
                id: headerCol
                anchors.fill: parent
                anchors.leftMargin: Theme.sp6
                anchors.rightMargin: Theme.sp6
                anchors.topMargin: Theme.sp3
                anchors.bottomMargin: Theme.sp3
                spacing: Theme.sp2

                RowLayout {
                    Layout.fillWidth: true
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

                Item {
                    id: headerSubSlot
                    visible: children.length > 0
                    Layout.fillWidth: true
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

        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true

            Flickable {
                id: bodyFlick
                anchors.fill: parent
                clip: true
                contentWidth: width
                contentHeight: bodyWrap.height
                boundsBehavior: Flickable.StopAtBounds

                Item {
                    id: bodyWrap
                    width: bodyFlick.width
                    height: bodyCol.implicitHeight + 2 * Theme.sp5

                    Column {
                        id: bodyCol
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.leftMargin: Theme.sp6
                        anchors.rightMargin: Theme.sp6
                        y: Theme.sp5
                        spacing: Theme.sp4
                    }
                }
            }
        }
    }
}

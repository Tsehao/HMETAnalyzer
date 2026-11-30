import QtQuick
import Theme

// Top-bar task centre (D10): a 34 px bordered button with a status dot and "%n task(s)"
// (active = running + queued), opening a 360 px Popover with task rows.
// model: JS array (assign a new array to update) or ListModel (call refresh() after in-place
// edits) of {id, title, detail, state: running|queued|failed|done, progress: 0..1}.
// The row list lives in TaskCentreList (shared with the shell task centre panel).
Item {
    id: root

    property var model: []
    property string footerText: ""
    property bool forceHover: false
    property bool forceOpen: false

    readonly property int activeCount: taskList.activeCount
    readonly property bool opened: pop.opened

    signal retryRequested(int index)
    signal openRunMonitorRequested()

    implicitWidth: trigger.width
    implicitHeight: 34

    function refresh() { taskList.refresh() }

    Connections {
        target: taskList
        function onActiveCountChanged() { tick.restart() }
    }

    // Trigger button.
    Rectangle {
        id: trigger
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        height: 34
        width: dot.width + 8 + countText.implicitWidth + 2 * 12
        radius: Theme.rMd
        border.width: 1
        border.color: (trigHover.hovered || root.forceHover) ? Theme.borderStrong : Theme.borderDefault
        color: (trigHover.hovered || root.forceHover || pop.opened) ? Theme.bgHover : Theme.bgSurface
        Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

        activeFocusOnTab: true
        Keys.onSpacePressed: root._toggle()
        Keys.onReturnPressed: root._toggle()

        HoverHandler {
            id: trigHover
            cursorShape: Qt.PointingHandCursor
        }
        TapHandler {
            onTapped: root._toggle()
        }

        StatusDot {
            id: dot
            anchors.left: parent.left
            anchors.leftMargin: 12
            anchors.verticalCenter: parent.verticalCenter
            status: taskList.runningCount > 0 ? "running" : taskList.failedCount > 0 ? "error"
                    : taskList.activeCount > 0 ? "ready" : "none"
        }

        Text {
            id: countText
            anchors.left: dot.right
            anchors.leftMargin: 8
            anchors.verticalCenter: parent.verticalCenter
            text: taskList.activeCount === 0 ? qsTr("No tasks") : qsTr("%n task(s)", "", taskList.activeCount)
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Font.Medium
            font.features: { "tnum": 1 }

            // Count change: the number ticks (dims and returns) over motion.base.
            SequentialAnimation {
                id: tick
                NumberAnimation { target: countText; property: "opacity"; to: 0.25; duration: Theme.motion.base / 2 }
                NumberAnimation { target: countText; property: "opacity"; to: 1; duration: Theme.motion.base / 2 }
            }
        }

    }

    function _toggle() {
        if (pop.opened) pop.close()
        else pop.open()
    }

    // D10 popover.
    Popover {
        id: pop
        parent: trigger
        align: "right"
        width: 360
        gap: 6

        Column {
            width: pop.width - 2 * pop.padding

            // Header.
            Item {
                width: parent.width
                height: 40

                Text {
                    anchors.left: parent.left
                    anchors.leftMargin: Theme.sp3
                    anchors.verticalCenter: parent.verticalCenter
                    text: qsTr("Tasks")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsSection
                    font.weight: Font.DemiBold
                }
            }

            Rectangle {
                width: parent.width
                height: 1
                color: Theme.borderDefault
            }

            TaskCentreList {
                id: taskList
                width: parent.width
                model: root.model
                onRetryRequested: (index) => root.retryRequested(index)
            }

            Rectangle {
                width: parent.width
                height: 1
                color: Theme.borderDefault
            }

            // Footer: link to the Run Monitor and the autosave/GPU status line.
            Item {
                width: parent.width
                height: 40

                Text {
                    id: link
                    anchors.left: parent.left
                    anchors.leftMargin: Theme.sp3
                    anchors.verticalCenter: parent.verticalCenter
                    text: qsTr("Open Run Monitor")
                    color: linkArea.containsMouse ? Theme.primaryHover : Theme.primary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Font.DemiBold
                    MouseArea {
                        id: linkArea
                        anchors.fill: parent
                        anchors.margins: -4
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: {
                            pop.close()
                            root.openRunMonitorRequested()
                        }
                    }
                }

                Text {
                    anchors.right: parent.right
                    anchors.rightMargin: Theme.sp3
                    anchors.verticalCenter: parent.verticalCenter
                    visible: root.footerText !== ""
                    text: root.footerText
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
            }
        }
    }
}

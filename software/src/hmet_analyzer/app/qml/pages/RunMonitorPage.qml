import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components
import "templates"

// Run Monitor: what this launch of the app has run, and its terminal.
// Two stacked panes: Run history on top, Terminal below. Each pane folds to its header
// (chevron), and the bar between them drags to share the height. The terminal shows what
// the console prints (app, pipeline and engine logs, Qt messages, uncaught errors) and
// exports the whole session as a text log that any editor or log viewer can follow.
Item {
    id: root

    required property var vm

    readonly property int finishedCount: _countState("done")
    readonly property int failedCount: _countState("failed")

    function _countState(state) {
        let n = 0
        const rows = root.vm.activeTasks
        for (let i = 0; i < rows.length; ++i)
            if (rows[i].state === state)
                n++
        return n
    }

    DashboardPage {
        id: page
        anchors.fill: parent
        title: qsTr("Run Monitor")
        subtitle: qsTr("Runs and terminal output since the app started")

        headerActions: [
            HeaderStats {
                id: headerStats
                anchors.verticalCenter: parent ? parent.verticalCenter : undefined
                items: [
                    {
                        label: qsTr("RUNNING"),
                        value: root.vm.activeTaskCount,
                        tone: root.vm.activeTaskCount > 0 ? "primary" : ""
                    },
                    { label: qsTr("FINISHED"), value: root.finishedCount },
                    {
                        label: qsTr("FAILED"),
                        value: root.failedCount,
                        tone: root.failedCount > 0 ? "danger" : ""
                    },
                    {
                        label: qsTr("ERRORS"),
                        value: root.vm.consoleErrorCount,
                        tone: root.vm.consoleErrorCount > 0 ? "danger" : ""
                    }
                ]
            }
        ]

        // Split area: history pane, drag bar, terminal pane.
        Item {
            id: split
            width: parent.width
            height: page.viewportHeight

            property real ratio: 0.38           // history share while both panes are open
            property bool historyOpen: true
            property bool terminalOpen: true
            property bool dragging: false
            readonly property int headerH: 46
            readonly property int handleH: 14
            readonly property real room: Math.max(0, height - handleH)
            readonly property real historyH: !historyOpen ? headerH
                : !terminalOpen ? room - headerH
                : Math.max(headerH + 60, Math.min(room - headerH - 80, room * ratio))

            // ---------------- Run history ----------------
            Rectangle {
                id: historyPane
                width: parent.width
                height: split.historyH
                radius: Theme.rLg
                color: Theme.bgSurface
                border.width: 1
                border.color: Theme.borderDefault
                clip: true
                Behavior on height {
                    enabled: !split.dragging
                    NumberAnimation { duration: Theme.dur(Theme.motion.base); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard }
                }

                RowLayout {
                    id: historyHeader
                    x: Theme.sp3
                    width: parent.width - 2 * Theme.sp3
                    height: split.headerH
                    spacing: Theme.sp2

                    IconButton {
                        icon: "chev-down"
                        size: 28
                        rotation: split.historyOpen ? 0 : -90
                        Behavior on rotation { NumberAnimation { duration: Theme.dur(Theme.motion.fast) } }
                        tooltip: split.historyOpen ? qsTr("Collapse") : qsTr("Expand")
                        onClicked: split.historyOpen = !split.historyOpen
                    }
                    Text {
                        text: qsTr("Run history")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                    Badge {
                        text: String(root.vm.activeTasks.length)
                        tone: "neutral"
                    }
                    Text {
                        Layout.fillWidth: true
                        text: qsTr("This launch only · newest first")
                        elide: Text.ElideRight
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }

                TaskCentreList {
                    id: historyList
                    visible: split.historyOpen
                    x: Theme.sp2
                    y: split.headerH
                    width: parent.width - 2 * Theme.sp2
                    maxListHeight: Math.max(0, historyPane.height - split.headerH - Theme.sp2)
                    model: root.vm.activeTasks
                    emptyText: qsTr("Nothing has run since the app started.")
                    showing: split.historyOpen
                    showActions: false
                }
            }

            // ---------------- Drag bar ----------------
            Item {
                id: handle
                y: historyPane.height
                width: parent.width
                height: split.handleH
                enabled: split.historyOpen && split.terminalOpen

                Rectangle {
                    anchors.centerIn: parent
                    width: 44
                    height: 4
                    radius: height / 2
                    color: handleArea.containsMouse || handleArea.pressed ? Theme.borderStrong : Theme.borderDefault
                    opacity: handle.enabled ? 1 : 0
                }
                MouseArea {
                    id: handleArea
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.SplitVCursor
                    property real pressY: 0
                    property real pressH: 0
                    onPressed: (mouse) => {
                        split.dragging = true
                        pressY = mapToItem(split, 0, mouse.y).y
                        pressH = historyPane.height
                    }
                    onPositionChanged: (mouse) => {
                        if (!pressed || split.room <= 0)
                            return
                        const y = mapToItem(split, 0, mouse.y).y
                        split.ratio = Math.max(0.12, Math.min(0.85, (pressH + y - pressY) / split.room))
                    }
                    onReleased: split.dragging = false
                    onCanceled: split.dragging = false
                    onDoubleClicked: split.ratio = 0.38
                }
            }

            // ---------------- Terminal ----------------
            Rectangle {
                id: terminalPane
                y: historyPane.height + split.handleH
                width: parent.width
                // Folded: just the header strip, like the history pane.
                height: split.terminalOpen ? split.height - y : split.headerH
                Behavior on height {
                    enabled: !split.dragging
                    NumberAnimation { duration: Theme.dur(Theme.motion.base); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard }
                }
                radius: Theme.rLg
                color: Theme.bgSurface
                border.width: 1
                border.color: Theme.borderDefault
                clip: true

                RowLayout {
                    id: terminalHeader
                    x: Theme.sp3
                    width: parent.width - 2 * Theme.sp3
                    height: split.headerH
                    spacing: Theme.sp2

                    IconButton {
                        icon: "chev-down"
                        size: 28
                        rotation: split.terminalOpen ? 0 : -90
                        Behavior on rotation { NumberAnimation { duration: Theme.dur(Theme.motion.fast) } }
                        tooltip: split.terminalOpen ? qsTr("Collapse") : qsTr("Expand")
                        onClicked: split.terminalOpen = !split.terminalOpen
                    }
                    Text {
                        text: qsTr("Terminal")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                    Badge {
                        visible: root.vm.consoleWarningCount > 0
                        text: qsTr("%1 warnings").arg(root.vm.consoleWarningCount)
                        tone: "warning"
                    }
                    Badge {
                        visible: root.vm.consoleErrorCount > 0
                        text: qsTr("%1 errors").arg(root.vm.consoleErrorCount)
                        tone: "danger"
                    }
                    Text {
                        Layout.fillWidth: true
                        text: root.vm.notice
                        elide: Text.ElideMiddle
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                    Segmented {
                        id: levelFilter
                        visible: split.terminalOpen
                        size: "sm"
                        model: [qsTr("All"), qsTr("Warnings & errors")]
                        currentIndex: 0
                    }
                    IconButton {
                        visible: split.terminalOpen
                        icon: "x"
                        size: 28
                        tooltip: qsTr("Clear the view (the export keeps everything)")
                        onClicked: {
                            consoleModel.clear()
                            root.vm.clearConsoleView()
                        }
                    }
                    Button {
                        text: qsTr("Export log…")
                        icon: "export"
                        variant: "secondary"
                        size: "sm"
                        onClicked: root.vm.exportConsole()
                    }
                }

                Rectangle {
                    id: screen
                    visible: split.terminalOpen
                    x: Theme.sp2
                    y: split.headerH
                    width: parent.width - 2 * Theme.sp2
                    height: Math.max(0, parent.height - split.headerH - Theme.sp2)
                    radius: Theme.rMd
                    color: Theme.stageBg

                    ListView {
                        id: consoleView
                        anchors.fill: parent
                        anchors.margins: Theme.sp3
                        clip: true
                        model: consoleModel
                        boundsBehavior: Flickable.StopAtBounds
                        // Follows new lines while the view sits at the bottom.
                        property bool follow: true
                        onMovementEnded: follow = atYEnd
                        onCountChanged: if (follow) Qt.callLater(positionViewAtEnd)

                        // A wrapping Text whose own height follows its implicitHeight
                        // loops ("Binding loop detected for property height"), so an
                        // outer item takes the height and the Text only wraps.
                        delegate: Item {
                            id: consoleRow
                            required property string line
                            required property string level
                            readonly property bool shown: levelFilter.currentIndex === 0
                                || level === "WARNING" || level === "ERROR" || level === "CRITICAL"
                            width: consoleView.width
                            height: shown ? consoleText.implicitHeight : 0
                            visible: shown

                            Text {
                                id: consoleText
                                width: parent.width
                                readonly property string level: consoleRow.level
                                text: consoleRow.line
                                wrapMode: Text.WrapAnywhere
                                textFormat: Text.PlainText
                                color: level === "ERROR" || level === "CRITICAL" ? "#F87171"
                                    : level === "WARNING" ? "#FBBF24"
                                    : level === "SUCCESS" ? "#86EFAC"
                                    : level === "DEBUG" ? "#64748B"
                                    : "#CBD5E1"
                                font.family: Theme.fontMono
                                font.pixelSize: Theme.fsCaption
                                lineHeight: 1.15
                            }
                        }
                    }

                    Text {
                        anchors.centerIn: parent
                        visible: consoleModel.count === 0
                        text: qsTr("No output yet.")
                        color: "#64748B"
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }

                    // Back to the newest line once the user has scrolled up.
                    Button {
                        visible: !consoleView.follow && consoleModel.count > 0
                        anchors.right: parent.right
                        anchors.bottom: parent.bottom
                        anchors.margins: Theme.sp3
                        text: qsTr("Latest")
                        icon: "chev-down"
                        variant: "inverse"
                        size: "sm"
                        onClicked: {
                            consoleView.follow = true
                            consoleView.positionViewAtEnd()
                        }
                    }
                }
            }
        }
    }

    ListModel { id: consoleModel }

    function _appendLines(rows) {
        for (let i = 0; i < rows.length; ++i)
            consoleModel.append({ line: rows[i].text, level: rows[i].level })
        const extra = consoleModel.count - 5000
        if (extra > 0)
            consoleModel.remove(0, extra)
    }

    Connections {
        target: root.vm
        function onConsoleAppended(rows) { root._appendLines(rows) }
    }
    Component.onCompleted: _appendLines(root.vm.consoleSnapshot())

    // Onboarding tour anchors (app/viewmodels/guide/run_monitor.py).
    GuideTarget { key: "runMonitor.history"; target: historyPane }
    GuideTarget { key: "runMonitor.terminal"; target: terminalPane }
    GuideTarget { key: "runMonitor.stats"; target: headerStats }
}

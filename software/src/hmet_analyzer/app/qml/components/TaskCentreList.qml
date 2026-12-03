import QtQuick
import Theme
import components

// Task rows shared by TaskCentre (top-bar popover), the shell task centre panel and Run Monitor.
// model: JS array / PySide QVariantList (assign a new array to update) or ListModel (call
// refresh() after in-place edits) of {id, title, detail, state, progress: 0..1} plus the optional
// fields {kind, indeterminate, canSkip, canRetry, meta}. meta: a short muted note on the right
// (Run Monitor history: start time and duration). state: queued | running | done | failed | skipped |
// stopped. Missing optional fields are fine: canRetry defaults to (state === "failed").
// Rows are keyed by `id` when given (so a changing message updates the row instead of replacing
// it), otherwise by `title`. Rows are small cards with 6 px gaps; the list grows to 336 px, then scrolls.
// Changed rows are updated in place, never re-created, so their entry animation does not replay.
Item {
    id: root

    property var model: []
    property string emptyText: qsTr("No tasks running")
    // Scroll the running row into view when it changes (not on every progress tick).
    property bool followRunning: false
    // false: a read-only list (no Skip / Retry), e.g. the Run Monitor history.
    property bool showActions: true
    // True while the host shows the list. A row that turns done plays its burst only then.
    property bool showing: true

    readonly property int activeCount: _active
    readonly property int runningCount: _running
    readonly property int failedCount: _failed

    signal retryRequested(int index)
    signal skipRequested(int index)

    property int _active: 0
    property int _running: 0
    property int _failed: 0
    property string _followKey: ""
    readonly property bool _alive: visible && (Window.window ? Window.window.visibility !== Window.Minimized : true)

    // The list grows to this height, then scrolls (a host that fills a pane sets its own height).
    property int maxListHeight: 336
    readonly property int _listMax: maxListHeight
    implicitHeight: taskModel.count === 0 ? 56 : scroller.height
    height: implicitHeight

    ListModel { id: taskModel }

    function _isSequence(m) {
        return m !== null && m !== undefined && typeof m === "object" && m.length !== undefined
    }

    function _count() {
        if (!model) return 0
        if (_isSequence(model)) return Number(model.length) || 0
        return model.count !== undefined ? (Number(model.count) || 0) : 0
    }

    function _itemAt(i) {
        return _isSequence(model) ? model[i] : model.get(i)
    }

    function _firstLine(text) {
        const lines = String(text || "").split(/\r?\n/)
        for (let i = 0; i < lines.length; i++) {
            const trimmed = lines[i].trim()
            if (trimmed !== "") return trimmed
        }
        return ""
    }

    // Diff the source into taskModel so new rows are inserted (and slide in) and others update in place.
    // Every row carries every role with a fixed type: ListModel takes its role set from the first insert.
    function refresh() {
        const n = _count()
        const src = []
        for (let i = 0; i < n; i++) {
            const t = _itemAt(i)
            const title = (t && t.title) ? String(t.title) : ""
            const rawDetail = (t && t.detail !== undefined) ? t.detail : ""
            const state = (t && t.state) ? String(t.state) : "queued"
            const progress = t ? (Number(t.progress) || 0) : 0
            src.push({
                rowKey: (t && t.id !== undefined && t.id !== "") ? String(t.id) : title,
                title: title,
                detail: _firstLine(rawDetail),
                state: state,
                progress: progress,
                kind: (t && t.kind) ? String(t.kind) : "task",
                indeterminate: !!(t && t.indeterminate === true),
                canSkip: !!(t && t.canSkip === true),
                canRetry: (t && t.canRetry !== undefined) ? t.canRetry === true : state === "failed",
                meta: (t && t.meta) ? String(t.meta) : ""
            })
        }
        for (let i = 0; i < src.length; i++) {
            const t = src[i]
            let j = -1
            for (let k = i; k < taskModel.count; k++) {
                if (taskModel.get(k).rowKey === t.rowKey) { j = k; break }
            }
            if (j < 0) {
                taskModel.insert(i, t)
            } else {
                while (j > i) { taskModel.remove(i); j-- }
                taskModel.set(i, t)
            }
        }
        while (taskModel.count > src.length) taskModel.remove(taskModel.count - 1)

        let active = 0, running = 0, failed = 0
        for (let i = 0; i < src.length; i++) {
            if (src[i].state === "running") { running++; active++ }
            else if (src[i].state === "queued") active++
            else if (src[i].state === "failed") failed++
        }
        _active = active
        _running = running
        _failed = failed
        if (root.followRunning)
            Qt.callLater(root._follow)
    }

    // Scroll the running row into view once per running row; progress never moves the list.
    function _follow() {
        let key = ""
        let index = -1
        for (let i = 0; i < taskModel.count; i++) {
            if (taskModel.get(i).state === "running") {
                key = taskModel.get(i).rowKey
                index = i
                break
            }
        }
        if (index < 0 || key === root._followKey) return
        root._followKey = key
        // Positioners lay out on the next frame; make the rows' y values current before reading them.
        rowsCol.forceLayout()
        const row = rowRepeater.itemAt(index)
        if (!row) return
        const top = row.y
        const bottom = row.y + row.height
        const viewTop = scroller.contentY
        const viewBottom = scroller.contentY + scroller.height
        if (top >= viewTop && bottom <= viewBottom) return
        const target = Math.max(0, Math.min(top - Theme.sp2, rowsCol.height + 16 - scroller.height))
        if (Theme.reduceMotion) {
            scroller.contentY = target
        } else {
            scrollAnim.to = target
            scrollAnim.restart()
        }
    }

    onModelChanged: refresh()
    Component.onCompleted: refresh()

    Connections {
        target: root.model && root.model.count !== undefined ? root.model : null
        ignoreUnknownSignals: true
        function onCountChanged() { root.refresh() }
    }

    NumberAnimation {
        id: scrollAnim
        target: scroller
        property: "contentY"
        duration: Theme.dur(Theme.motion.base)
        easing.type: Easing.Bezier
        easing.bezierCurve: Theme.easing.standard
    }

    Text {
        visible: taskModel.count === 0
        anchors.fill: parent
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        text: root.emptyText
        color: Theme.textMuted
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsLabel
    }

    Flickable {
        id: scroller
        objectName: "taskCentreScroller"
        width: root.width
        height: taskModel.count === 0 ? 0 : Math.min(rowsCol.implicitHeight + 16, root._listMax)
        visible: taskModel.count > 0
        clip: true
        contentWidth: width
        contentHeight: rowsCol.implicitHeight + 16
        interactive: contentHeight > height
        boundsBehavior: Flickable.StopAtBounds
        // The user taking over the scroll ends an automatic follow.
        onMovementStarted: scrollAnim.stop()

        Column {
            id: rowsCol
            x: Theme.sp2
            y: Theme.sp2
            width: scroller.width - 2 * Theme.sp2
            spacing: 6

            Repeater {
                id: rowRepeater
                model: taskModel
                delegate: Rectangle {
                    id: rowItem
                    required property string title
                    required property string detail
                    required property string state
                    required property real progress
                    required property string kind
                    required property bool indeterminate
                    required property bool canSkip
                    required property bool canRetry
                    required property string meta
                    required property int index

                    readonly property bool _running: state === "running"
                    readonly property bool _queued: state === "queued"
                    readonly property bool _failed: state === "failed"
                    readonly property bool _done: state === "done"
                    property string _lastState: ""

                    width: rowsCol.width
                    height: Math.max(mid.implicitHeight, 28) + 2 * Theme.sp2 + 2
                    radius: Theme.rMd
                    color: _running ? Theme.bgCanvas : Theme.bgSurface
                    border.width: 1
                    border.color: _running ? Theme.primaryBorder : Theme.borderDefault
                    Behavior on color { ColorAnimation { duration: Theme.motion.base } }

                    // D10 row slide-in from the top (motion.base) with fade when the list is shown.
                    opacity: (root.visible && !Theme.reduceMotion) ? 0 : 1
                    transform: Translate {
                        id: slide
                        y: (root.visible && !Theme.reduceMotion) ? -6 : 0
                    }
                    Component.onCompleted: {
                        _lastState = state
                        if (root.visible && !Theme.reduceMotion)
                            enterAnim.start()
                    }
                    // A row that turns done while the list is shown bursts from its icon tile.
                    onStateChanged: {
                        if (state === "done" && _lastState !== "done" && root.showing && root._alive)
                            burst.burstFrom(ic, 8)
                        _lastState = state
                    }
                    ParallelAnimation {
                        id: enterAnim
                        NumberAnimation {
                            target: rowItem; property: "opacity"; to: 1
                            duration: Theme.dur(Theme.motion.base)
                            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
                        }
                        NumberAnimation {
                            target: slide; property: "y"; to: 0
                            duration: Theme.dur(Theme.motion.base)
                            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
                        }
                    }

                    // Icon tile (28 px).
                    Rectangle {
                        id: ic
                        anchors.left: parent.left
                        anchors.leftMargin: Theme.sp2
                        anchors.verticalCenter: parent.verticalCenter
                        width: 28
                        height: 28
                        radius: 8
                        color: rowItem._failed ? Theme.dangerSubtle
                              : rowItem._done ? Theme.successSubtle
                              : rowItem._running ? Theme.primarySubtle
                              : Theme.bgSubtle

                        Icon {
                            anchors.centerIn: parent
                            size: 15
                            name: rowItem._failed ? "x"
                                  : rowItem._done ? "check"
                                  : rowItem._queued ? "clock"
                                  : rowItem._running ? "refresh"
                                  : "minus"
                            color: rowItem._failed ? Theme.danger
                                  : rowItem._done ? Theme.success
                                  : rowItem._running ? Theme.primary
                                  : Theme.textSecondary
                            // Running spinner (stops under reduce motion or when hidden). The angle is
                            // a separate property, so a finished row shows its icon upright again.
                            property real spin: 0
                            rotation: rowItem._running ? spin : 0
                            NumberAnimation on spin {
                                running: rowItem._running && root._alive && !Theme.reduceMotion
                                from: 0
                                to: 360
                                duration: Theme.motion.loopShimmer
                                loops: Animation.Infinite
                            }
                        }
                    }

                    // Right slot: percentage, skip, state word or Retry. Only visible children take room.
                    Row {
                        id: right
                        anchors.right: parent.right
                        anchors.rightMargin: Theme.sp2
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 6

                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            visible: rowItem.meta !== ""
                            text: rowItem.meta
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            font.features: { "tnum": 1 }
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            visible: rowItem._running && !rowItem.indeterminate
                            text: Math.round(rowItem.progress * 100) + "%"
                            color: Theme.textSecondary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: Font.Medium
                            font.features: { "tnum": 1 }
                        }
                        IconButton {
                            anchors.verticalCenter: parent.verticalCenter
                            visible: root.showActions && rowItem._running && rowItem.canSkip
                            icon: "x"
                            size: 24
                            tooltip: qsTr("Skip this item")
                            onClicked: root.skipRequested(rowItem.index)
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            visible: rowItem._queued
                            text: qsTr("Queued")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            font.weight: Font.Medium
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            visible: rowItem._done
                            text: qsTr("Done")
                            color: Theme.success
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            font.weight: Font.DemiBold
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            visible: rowItem.state === "skipped"
                            text: qsTr("Skipped")
                            color: Theme.textSecondary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            font.weight: Font.Medium
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            visible: rowItem.state === "stopped"
                            text: qsTr("Stopped")
                            color: Theme.textSecondary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            font.weight: Font.Medium
                        }
                        Button {
                            anchors.verticalCenter: parent.verticalCenter
                            visible: root.showActions && rowItem._failed && rowItem.canRetry
                            variant: "secondary"
                            size: "sm"
                            text: qsTr("Retry")
                            onClicked: root.retryRequested(rowItem.index)
                        }
                    }

                    Column {
                        id: mid
                        anchors.left: ic.right
                        anchors.leftMargin: 10
                        anchors.right: right.left
                        anchors.rightMargin: Theme.sp2
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 2

                        Text {
                            width: parent.width
                            text: rowItem.title
                            maximumLineCount: 1
                            elide: Text.ElideRight
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: Font.DemiBold
                        }
                        Text {
                            width: parent.width
                            text: rowItem.detail
                            maximumLineCount: 1
                            elide: Text.ElideRight
                            color: rowItem._failed ? Theme.danger : Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                        ProgressBar {
                            visible: rowItem._running
                            width: parent.width
                            height: 6
                            indeterminate: rowItem.indeterminate
                            value: rowItem.progress
                        }
                    }
                }
            }
        }
    }

    // Burst for rows that finish (page-level, above the rows, never clipped by the scroller).
    ScatterBurst {
        id: burst
        anchors.fill: parent
    }
}

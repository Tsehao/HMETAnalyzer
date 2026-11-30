import QtQuick
import Theme

// Task rows shared by TaskCentre (top-bar popover) and the shell task centre panel (Q3).
// model: JS array / PySide QVariantList (assign a new array to update) or ListModel (call
// refresh() after in-place edits) of {id, title, detail, state: running|queued|failed|done, progress: 0..1}.
// Rows are keyed by `id` when given (so a changing message updates the row instead of replacing
// it), otherwise by `title`. New rows slide in (D10); the list grows to 320 px then scrolls.
Item {
    id: root

    property var model: []
    property string emptyText: qsTr("No tasks running")

    readonly property int activeCount: _active
    readonly property int runningCount: _running
    readonly property int failedCount: _failed

    signal retryRequested(int index)

    property int _active: 0
    property int _running: 0
    property int _failed: 0
    readonly property bool _alive: visible && (Window.window ? Window.window.visibility !== Window.Minimized : true)

    implicitHeight: taskModel.count === 0 ? 56 : Math.min(rowsCol.implicitHeight, 320)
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
                progress: progress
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
    }

    onModelChanged: refresh()
    Component.onCompleted: refresh()

    Connections {
        target: root.model && root.model.count !== undefined ? root.model : null
        ignoreUnknownSignals: true
        function onCountChanged() { root.refresh() }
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
        width: root.width
        height: taskModel.count === 0 ? 0 : Math.min(rowsCol.implicitHeight, 320)
        visible: taskModel.count > 0
        clip: true
        contentWidth: width
        contentHeight: rowsCol.implicitHeight
        interactive: contentHeight > height
        boundsBehavior: Flickable.StopAtBounds

        Column {
            id: rowsCol
            width: scroller.width

            Repeater {
                model: taskModel
                delegate: Item {
                    id: rowItem
                    required property string title
                    required property string detail
                    required property string state
                    required property real progress
                    required property int index

                    readonly property bool _running: state === "running"
                    readonly property bool _queued: state === "queued"
                    readonly property bool _failed: state === "failed"
                    readonly property bool _done: state === "done"

                    width: rowsCol.width
                    height: mid.implicitHeight + 2 * Theme.sp2 + 2

                    // D10 row slide-in from the top (motion.base) with fade when already visible.
                    opacity: (root.visible && !Theme.reduceMotion) ? 0 : 1
                    transform: Translate {
                        id: slide
                        y: (root.visible && !Theme.reduceMotion) ? -6 : 0
                    }
                    Component.onCompleted: {
                        if (root.visible && !Theme.reduceMotion)
                            enterAnim.start()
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
                              : rowItem._queued ? Theme.bgSubtle
                              : Theme.primarySubtle

                        Icon {
                            anchors.centerIn: parent
                            size: 15
                            name: rowItem._failed ? "x" : rowItem._done ? "check" : rowItem._queued ? "clock" : "refresh"
                            color: rowItem._failed ? Theme.danger : rowItem._done ? Theme.success
                                   : rowItem._queued ? Theme.textSecondary : Theme.primary
                            // Running spinner (stops under reduce motion or when hidden).
                            NumberAnimation on rotation {
                                running: rowItem._running && root._alive && !Theme.reduceMotion
                                from: 0
                                to: 360
                                duration: Theme.motion.loopShimmer
                                loops: Animation.Infinite
                            }
                        }
                    }

                    // Right slot: percentage, "Queued", or Retry.
                    Item {
                        id: right
                        anchors.right: parent.right
                        anchors.rightMargin: Theme.sp2
                        anchors.verticalCenter: parent.verticalCenter
                        width: 64
                        height: 30

                        Text {
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            visible: rowItem._running
                            text: Math.round(rowItem.progress * 100) + "%"
                            color: Theme.textSecondary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: Font.Medium
                            font.features: { "tnum": 1 }
                        }
                        Text {
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            visible: rowItem._queued
                            text: qsTr("Queued")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            font.weight: Font.Medium
                        }
                        Text {
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            visible: rowItem._done
                            text: qsTr("Done")
                            color: Theme.success
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            font.weight: Font.DemiBold
                        }
                        Button {
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            visible: rowItem._failed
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
                            value: rowItem.progress
                        }
                    }
                }
            }
        }
    }
}

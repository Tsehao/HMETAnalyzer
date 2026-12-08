import QtQuick
import Theme

// A Column of rows keyed by a field, where rows that are added or removed make room smoothly
// (audit item M4). Use it in place of `Column { Repeater { model: vm.rows; delegate: ... } }`:
//
//   KeyedColumn {
//       id: list
//       width: parent.width
//       rowSpacing: Theme.sp2       // not `spacing`: the gap closes with a removed row
//       rows: root.vm.aois          // plain array of row objects
//       keyField: "id"
//       resetToken: root.vm.recordingId   // optional: a change here applies the next rows at once
//       delegate: Rectangle { required property var modelData; width: list.width; height: 52 }
//   }
//
// The delegate gets `modelData` (the row object), as with a Repeater over an array; it is
// updated in place when the row's content changes, so local state (hover, an open editor)
// survives. Use indexOfKey(key) for the row's index in the source array.
//
// Motion: rows below an insert or removal shift over motion.base (standard easing). A new row
// fades in after half the shift. A removed row fades out (motion.fast, no input), then its height
// closes over motion.base and the rows below follow. The first fill, a resetToken change or a big
// change (see KeyedListModel) applies at once. Reduced motion: nothing moves, rows only fade.
Column {
    id: root

    property var rows: []
    property string keyField: "id"
    property Component delegate
    // Set false to apply every change at once.
    property bool animate: true
    // Rows fade in on insert; a host whose rows run their own entry animation turns this off.
    property bool fadeInserts: true
    property var resetToken: undefined
    // Gap between rows. Each row but the first carries it above itself, so a removed row takes
    // its gap with it as it closes. Leave the Column's own `spacing` at 0.
    property real rowSpacing: 0

    readonly property int count: keyed.liveCount
    readonly property alias keyedModel: keyed

    property bool _shifting: false
    property int _closing: 0
    property bool _synced: false
    property var _syncedToken: undefined

    function indexOfKey(key) { return keyed.indexOfKey(String(key)) }

    // Row item (the delegate instance) for a key, or null.
    function itemForKey(key) {
        for (let i = 0; i < rep.count; i++) {
            const slot = rep.itemAt(i)
            if (slot && slot.key === String(key)) return slot.content
        }
        return null
    }

    function _sync() {
        const sameToken = root._synced && root._syncedToken === root.resetToken
        const animated = keyed.sync(root.rows, root.keyField, root.animate && sameToken)
        root._synced = true
        root._syncedToken = root.resetToken
        if (animated) {
            root._shifting = true
            shiftTimer.restart()
        }
    }

    // Deferred, so a view model that updates its rows and the reset token in either order is
    // seen as one change.
    onRowsChanged: Qt.callLater(root._sync)
    Component.onCompleted: root._sync()

    // Displacement transitions run only right after a keyed change, never on a resize.
    Timer {
        id: shiftTimer
        interval: Theme.motion.base + Theme.motion.fast
        onTriggered: root._shifting = false
    }

    move: Transition {
        enabled: root._shifting && root._closing === 0
        NumberAnimation {
            properties: "y"
            duration: Theme.move(Theme.motion.base)
            easing.type: Easing.Bezier
            easing.bezierCurve: Theme.easing.standard
        }
    }

    KeyedListModel { id: keyed }

    Repeater {
        id: rep
        model: keyed

        delegate: Item {
            id: slot
            required property string key
            required property bool leaving
            required property bool fresh
            required property int rev
            required property int index

            readonly property var rowData: { rev; return keyed.rowFor(key) }
            property Item content: null
            // 1 = open, 0 = closed (a leaving row closes its height before it is removed).
            property real openness: 1
            property bool _closingCounted: false

            width: root.width
            // The gap above the row (none for the first row) eases when a row above is removed.
            property real topGap: index > 0 ? root.rowSpacing : 0
            Behavior on topGap {
                enabled: root._shifting
                NumberAnimation { duration: Theme.move(Theme.motion.base); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard }
            }
            height: content ? (content.height + topGap) * openness : 0
            clip: openness < 1
            enabled: !leaving

            Component.onCompleted: {
                if (!root.delegate) return
                const made = root.delegate.createObject(slot, { modelData: slot.rowData })
                if (!made) return
                made.modelData = Qt.binding(function() { return slot.rowData })
                made.y = Qt.binding(function() { return slot.topGap })
                slot.content = made
                if (fresh && root.fadeInserts) {
                    slot.opacity = 0
                    enterAnim.start()
                }
                if (leaving) leaveAnim.start()
            }
            Component.onDestruction: slot._uncountClosing()

            onLeavingChanged: {
                if (leaving) {
                    enterAnim.stop()
                    leaveAnim.start()
                } else {
                    leaveAnim.stop()
                    slot._uncountClosing()
                    slot.openness = 1
                    reviveAnim.start()
                }
            }

            function _countClosing() {
                if (_closingCounted) return
                _closingCounted = true
                root._closing += 1
            }
            function _uncountClosing() {
                if (!_closingCounted) return
                _closingCounted = false
                root._closing = Math.max(0, root._closing - 1)
            }

            SequentialAnimation {
                id: enterAnim
                PauseAnimation { duration: Theme.move(Theme.motion.base) / 2 }
                NumberAnimation {
                    target: slot; property: "opacity"; to: 1
                    duration: Theme.fade(160)
                    easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
                }
            }

            NumberAnimation {
                id: reviveAnim
                target: slot; property: "opacity"; to: 1
                duration: Theme.fade(Theme.motion.fast)
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
            }

            SequentialAnimation {
                id: leaveAnim
                NumberAnimation {
                    target: slot; property: "opacity"; to: 0
                    duration: Theme.fade(Theme.motion.fast)
                    easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
                }
                ScriptAction { script: slot._countClosing() }
                NumberAnimation {
                    target: slot; property: "openness"; to: 0
                    duration: Theme.move(Theme.motion.base)
                    easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
                }
                ScriptAction {
                    script: {
                        slot._uncountClosing()
                        keyed.finishLeave(slot.key)
                    }
                }
            }
        }
    }
}

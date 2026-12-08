import QtQuick
import Theme

// Motion for one shared selection pill (sidebar highlight, segmented pill, tab
// underline, pill tabs). Non-visual: the owner binds its pill to start / end
// (along the travel axis) and to crossScale (thickness across it).
//
// When `key` (the selection) changes, the edge on the side the pill travels
// towards moves first (motion.base) and the other edge follows (motion.trail),
// so the pill stretches on the way and settles at its new size. A new
// selection during the move continues from the current edges.
// When only the geometry changes (window resize, language switch, rows moving)
// the pill snaps: resizing is not a transition. Reduced motion snaps too.
//
//   SelectionTrack { id: track; key: root.currentIndex
//                    targetStart: cur.x; targetEnd: cur.x + cur.width; squeeze: 0.10 }
//   Rectangle { x: track.start; width: track.length; height: h * track.crossScale }
Item {
    id: root
    visible: false
    width: 0
    height: 0

    // Where the selected item is.
    property real targetStart: 0
    property real targetEnd: 0
    // Selection identity; a change runs the edge motion.
    property var key: undefined
    // false: every change snaps (e.g. while a page sets its first state).
    property bool animate: true
    // Largest thinning across the travel axis at full stretch (0.10 = 10%).
    property real squeeze: 0

    // Where the pill is drawn.
    property real start: 0
    property real end: 0
    readonly property real length: end - start
    readonly property bool moving: anim.running
    readonly property real stretch: {
        if (!anim.running || _travel < 1)
            return 0
        const rest = Math.max(_fromLen, _toLen)
        return Math.max(0, Math.min(1, (length - rest) / (0.3 * _travel)))
    }
    readonly property real crossScale: 1 - squeeze * stretch

    property var _shownKey: undefined
    property bool _placed: false
    property real _fromLen: 0
    property real _toLen: 0
    property real _travel: 0

    // Snap to the target now (also used by owners that must not animate a change).
    function jump() {
        anim.stop()
        start = targetStart
        end = targetEnd
        _shownKey = key
        _placed = true
    }

    function _sync() {
        // Nothing shown yet (zero length): the first placement never animates.
        if (!_placed || !animate || Theme.move(1) === 0 || Math.abs(length) < 0.5) {
            jump()
            return
        }
        if (key !== _shownKey) {
            _shownKey = key
            _run()
        } else if (anim.running) {
            _run()  // the target moved during the motion: continue towards it
        } else {
            jump()  // geometry only: no transition
        }
    }

    function _run() {
        if (Math.abs(targetStart - start) < 0.5 && Math.abs(targetEnd - end) < 0.5) {
            jump()
            return
        }
        _fromLen = end - start
        _toLen = targetEnd - targetStart
        _travel = (Math.abs(targetStart - start) + Math.abs(targetEnd - end)) / 2
        const forward = (targetStart + targetEnd) >= (start + end)
        anim.stop()
        startAnim.to = targetStart
        endAnim.to = targetEnd
        // The edge facing the direction of travel leads.
        startAnim.duration = forward ? Theme.motion.trail : Theme.motion.base
        endAnim.duration = forward ? Theme.motion.base : Theme.motion.trail
        anim.start()
    }

    onTargetStartChanged: Qt.callLater(root._sync)
    onTargetEndChanged: Qt.callLater(root._sync)
    onKeyChanged: Qt.callLater(root._sync)
    Component.onCompleted: jump()

    ParallelAnimation {
        id: anim
        NumberAnimation {
            id: startAnim
            target: root; property: "start"
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.expand
        }
        NumberAnimation {
            id: endAnim
            target: root; property: "end"
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.expand
        }
    }
}

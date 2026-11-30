import QtQuick
import Theme

// One-shot graphite particle burst (motion checklist 3.1). Sixteen 3-7 px dots leave the centre
// of the source and drift up and to the right while they fade and shrink over 280-460 ms, then
// the list clears itself. Put it on a page-level layer (anchors.fill: parent, declared after the
// content) so it outlives the control or row that triggered it. Call burstFrom(item) and then the
// delete slot: nothing waits on the particles. burstFrom(item, true) adds a burst to one that is
// still running (a cascade bursts every card of its branch). Under reduceMotion nothing is spawned.
Item {
    id: root

    property int count: 16
    readonly property var dotColors: ["#1F2937", "#374151", "#6B7280", "#9CA3AF", "#CBD2DA"]
    property int _pending: 0
    // Bumped by every replacing burst, so particles of an older burst never touch the counter.
    property int _gen: 0

    function burstFrom(source, append) {
        if (Theme.reduceMotion || !source)
            return
        clearTimer.stop()
        if (!append) {
            particles.clear()
            _pending = 0
            _gen += 1
        }
        const c = source.mapToItem(root, source.width / 2, source.height / 2)
        const spreadX = Math.min(source.width, 160)
        for (let i = 0; i < count; i++) {
            const sx = c.x + (Math.random() - 0.5) * spreadX
            const sy = c.y + (Math.random() - 0.5) * source.height
            const size = 3 + Math.random() * 4
            // Keep the drift inside the page: a control at the right edge must not throw its dots out of view.
            const roomRight = Math.max(4, root.width - sx - 6)
            const dx = Math.min(18 + Math.random() * 54, roomRight)
            const dy = -26 + Math.random() * 34
            particles.append({
                ox: sx - size / 2,
                oy: sy - size / 2,
                tx: sx - size / 2 + dx,
                ty: sy - size / 2 + dy,
                dsz: size,
                ddur: Math.round(280 + Math.random() * 180),
                dcolor: root.dotColors[i % root.dotColors.length],
                pgen: _gen
            })
            _pending += 1
        }
    }

    function _particleDone(gen) {
        if (gen !== _gen)
            return
        _pending -= 1
        if (_pending <= 0)
            clearTimer.restart()
    }

    // Clears on the next event-loop turn, never inside the animation's own finished signal.
    Timer {
        id: clearTimer
        interval: 0
        onTriggered: particles.clear()
    }

    // A ListModel, not a replaced array: appending leaves the particles already in flight untouched.
    ListModel { id: particles }

    Repeater {
        model: particles

        delegate: Rectangle {
            id: dot

            x: model.ox
            y: model.oy
            width: model.dsz
            height: model.dsz
            radius: width / 2
            color: model.dcolor
            opacity: 0.9

            ParallelAnimation {
                running: true
                NumberAnimation {
                    target: dot; property: "x"; to: model.tx
                    duration: Theme.dur(model.ddur); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
                }
                NumberAnimation {
                    target: dot; property: "y"; to: model.ty
                    duration: Theme.dur(model.ddur); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
                }
                NumberAnimation {
                    target: dot; property: "scale"; to: 0.2
                    duration: Theme.dur(model.ddur); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
                }
                NumberAnimation {
                    target: dot; property: "opacity"; to: 0
                    duration: Theme.dur(model.ddur); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
                }
                onFinished: root._particleDone(model.pgen)
            }
        }
    }
}

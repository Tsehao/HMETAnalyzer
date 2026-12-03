import QtQuick
import Theme

// Radial one-shot particle burst (the calmer sibling of DeleteBurst). 3-7 px graphite dots start
// around the source's edge and move 14-38 px outwards while they fade and shrink over 280-460 ms,
// the same colours and timing as DeleteBurst. Put it on a page-level layer (anchors.fill: parent,
// declared after the content) so it outlives the card or row that triggered it. Bursts add up:
// a second burst during a running one appends to it. Nothing is spawned under reduceMotion.
//   burstFrom(item, 14)   particles around the item's edge
//   burstAt(x, y, 14)     particles around a point (root coordinates)
//   clear()               drop everything now (step change, close)
//   drained()             every particle of the running bursts has finished
Item {
    id: root

    // Graphite by default; an action may tint its burst (confirm green, delete red).
    property var dotColors: ["#1F2937", "#374151", "#6B7280", "#9CA3AF", "#CBD2DA"]
    property int _pending: 0
    // Bumped by clear(), so particles of an older burst never touch the counter.
    property int _gen: 0

    signal drained()

    function burstFrom(source, count) {
        if (Theme.reduceMotion || !source)
            return
        const c = source.mapToItem(root, source.width / 2, source.height / 2)
        _spawn(c.x, c.y, source.width / 2, source.height / 2, count === undefined ? 14 : count)
    }

    function burstAt(x, y, count) {
        if (Theme.reduceMotion)
            return
        _spawn(x, y, 0, 0, count === undefined ? 14 : count)
    }

    function clear() {
        clearTimer.stop()
        particles.clear()
        _pending = 0
        _gen += 1
    }

    function _spawn(cx, cy, rx, ry, count) {
        clearTimer.stop()
        for (let i = 0; i < count; i++) {
            const a = Math.random() * 2 * Math.PI
            const size = 3 + Math.random() * 4
            const sx = cx + Math.cos(a) * rx
            const sy = cy + Math.sin(a) * ry
            const dist = 14 + Math.random() * 24
            particles.append({
                ox: sx - size / 2,
                oy: sy - size / 2,
                tx: sx - size / 2 + Math.cos(a) * dist,
                ty: sy - size / 2 + Math.sin(a) * dist,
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
        if (_pending <= 0) {
            _pending = 0
            clearTimer.restart()
            root.drained()
        }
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

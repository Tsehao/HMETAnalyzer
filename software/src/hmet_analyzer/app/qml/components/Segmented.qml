import QtQuick
import Theme

// Segmented control (sheet .segmented). Container bgSubtle, radius rSm, padding 2.
// ONE selected pill slides and resizes to the selected option (B3 selection, C7 speed selector):
// x/width Behavior, base, standard. Selected = bgSurface pill with a 1 px subtle line.
// size: md (26 px options) | sm (22 px options).
Item {
    id: root

    property var model: []
    property int currentIndex: 0
    property string size: "md"

    // Gallery hook
    property bool forceFocus: false

    readonly property real segH: size === "sm" ? 22 : 26
    readonly property int padX: size === "sm" ? 8 : 10
    readonly property Item currentOpt: (rep.count > 0 && currentIndex >= 0 && currentIndex < rep.count) ? rep.itemAt(currentIndex) : null

    // Set once the control exists so the first placement does not animate from 0.
    property bool ready: false

    signal activated(int index)

    function choose(i) {
        if (i < 0 || i >= model.length || i === currentIndex)
            return
        currentIndex = i
        activated(i)
    }
    function step(d) {
        if (model.length > 0)
            choose(Math.max(0, Math.min(model.length - 1, currentIndex + d)))
    }

    Component.onCompleted: ready = true

    // Natural width is the sum of each option's own width. When a page makes the control
    // wider (width: parent.width), the options share the track equally instead of
    // bunching at the left. The sum is kept separately so it never depends on width.
    property real _naturalSum: 0
    function _recalcNatural() {
        let s = 0
        for (let i = 0; i < rep.count; ++i) {
            const it = rep.itemAt(i)
            if (it)
                s += it.naturalW
        }
        _naturalSum = s
    }
    readonly property bool _stretched: rep.count > 0 && width > _naturalSum + 4.5
    readonly property real _slotW: rep.count > 0 ? (width - 4) / rep.count : 0

    implicitWidth: _naturalSum + 4
    implicitHeight: segH + 4
    width: implicitWidth
    height: implicitHeight
    activeFocusOnTab: true
    opacity: enabled ? 1 : 0.45

    Keys.onLeftPressed: root.step(-1)
    Keys.onRightPressed: root.step(1)

    Rectangle {
        id: bg
        anchors.fill: parent
        radius: Theme.rSm
        color: Theme.bgSubtle
        // Outline keeps the track visible on bgSubtle panels such as inspector footers.
        border.width: 1
        border.color: Theme.borderDefault
    }

    FocusRing {
        target: bg
        shown: root.activeFocus || root.forceFocus
        targetRadius: Theme.rSm
    }

    // The single sliding pill (B3 / C7): leading edge first, trailing edge follows,
    // up to 10% thinner while stretched. Resizing the control only snaps it.
    SelectionTrack {
        id: pillTrack
        key: root.currentIndex
        animate: root.ready
        squeeze: 0.10
        targetStart: root.currentOpt ? 2 + root.currentOpt.x : 2
        targetEnd: root.currentOpt ? 2 + root.currentOpt.x + root.currentOpt.width : 2
    }
    Rectangle {
        id: pill
        readonly property real thick: root.segH * pillTrack.crossScale
        y: 2 + (root.segH - thick) / 2
        height: thick
        visible: root.currentOpt !== null
        x: pillTrack.start
        width: pillTrack.length
        radius: Math.min(Theme.rSm - 1, thick / 2)
        color: Theme.bgSurface
        border.width: 1
        border.color: Theme.borderDefault
    }

    Row {
        id: row
        x: 2
        y: 2
        height: root.segH

        Repeater {
            id: rep
            model: root.model
            onCountChanged: root._recalcNatural()

            delegate: Item {
                id: opt
                required property var modelData
                required property int index

                readonly property bool isSel: index === root.currentIndex
                readonly property bool hot: optHover.hovered && !isSel

                readonly property real naturalW: label.implicitWidth + 2 * root.padX
                onNaturalWChanged: root._recalcNatural()
                Component.onCompleted: root._recalcNatural()

                width: root._stretched ? root._slotW : naturalW
                height: root.segH

                // Hover tint on unselected options (sheet .segmented span.is-hover).
                Rectangle {
                    anchors.fill: parent
                    radius: Theme.rSm - 1
                    color: opt.hot ? Theme.borderDefault : "transparent"
                    Behavior on color { ColorAnimation { duration: Theme.motion.fast } }
                }

                Text {
                    id: label
                    anchors.centerIn: parent
                    text: opt.modelData
                    font.family: Theme.fontFamily
                    font.pixelSize: root.size === "sm" ? Theme.fsMicro : Theme.fsControlSm
                    font.weight: opt.isSel ? Theme.weightSemibold : Theme.weightMedium
                    color: (opt.isSel || opt.hot) ? Theme.textPrimary : Theme.textSecondary
                    Behavior on color { ColorAnimation { duration: Theme.motion.fast } }
                }

                HoverHandler {
                    id: optHover
                    enabled: root.enabled
                }
                TapHandler {
                    enabled: root.enabled
                    onTapped: root.choose(opt.index)
                }
            }
        }
    }
}

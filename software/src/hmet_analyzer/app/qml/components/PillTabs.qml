import QtQuick
import QtQuick.Effects
import HmetItems
import Theme

// Pill tabs for a page header: one rounded white track holding a row of rounded
// tabs; the current tab is dark with white text. Modelled on the Uiverse
// "cir-tabs" the user picked. Both the track and the tabs are fully rounded, and
// the tab radius is the track radius minus the inset, so the corners run parallel.
// Changing tabs slides one dark pill (with its shadow) to the new tab: the leading
// edge first, the trailing edge after, up to 10% thinner while stretched
// (SelectionTrack); the text colours fade in motion.fast (120 ms, ease out) so they keep up with the pill.
// Controlled: it never sets currentIndex itself; the page sets it.
//   PillTabs { model: [qsTr("A"), qsTr("B")]; currentIndex: 0; onActivated: (i) => ... }
// Pages that share one tab group across separate engines (the Epoch pages) pass
// `active` (the page is on screen) and a `memoKey`: when the page becomes active
// the tabs start at the previous page's tab and slide to their own.
Item {
    id: root

    property var model: []
    property int currentIndex: 0
    property var disabledIndexes: []
    property bool active: true
    property string memoKey: ""
    signal activated(int index)

    // What the tabs show; differs from currentIndex only while entering a page.
    property int shownIndex: currentIndex
    property bool animate: true

    readonly property int borderW: 1
    readonly property int inset: 4
    readonly property int gap: 4
    readonly property int tabH: 30
    readonly property int tabPadX: 18
    readonly property int duration: Theme.motion.fast
    readonly property var curve: [0.22, 1, 0.36, 1, 1, 1]

    implicitWidth: row.implicitWidth + 2 * (borderW + inset)
    implicitHeight: tabH + 2 * (borderW + inset)
    width: implicitWidth
    height: implicitHeight
    activeFocusOnTab: true

    function enabledAt(i) { return i >= 0 && i < root.model.length && root.disabledIndexes.indexOf(i) < 0 }
    function select(i) {
        if (!enabledAt(i) || i === root.currentIndex) return
        if (root.memoKey !== "") memo.write(root.memoKey, root.currentIndex)
        root.activated(i)
    }
    function move(step) {
        const n = root.model.length
        let i = root.currentIndex
        for (let k = 0; k < n; ++k) {
            i = (i + step + n) % n
            if (enabledAt(i)) { select(i); return }
        }
    }
    // Start at the previous page's tab without animation, then slide to our own.
    function enter() {
        if (root.memoKey === "") return
        const from = memo.read(root.memoKey, root.currentIndex)
        memo.write(root.memoKey, root.currentIndex)
        if (from === root.currentIndex || from < 0 || from >= root.model.length) {
            root.shownIndex = Qt.binding(() => root.currentIndex)
            return
        }
        root.animate = false
        root.shownIndex = from
        pillTrack.jump()
        root.animate = true
        Qt.callLater(() => { root.shownIndex = Qt.binding(() => root.currentIndex) })
    }

    readonly property Item shownTab: (rep.count > 0 && shownIndex >= 0 && shownIndex < rep.count) ? rep.itemAt(shownIndex) : null
    onActiveChanged: if (active) enter()
    onCurrentIndexChanged: if (active && memoKey !== "") memo.write(memoKey, currentIndex)
    Component.onCompleted: if (active && memoKey !== "") memo.write(memoKey, currentIndex)

    SharedState { id: memo }

    Keys.onLeftPressed: move(-1)
    Keys.onRightPressed: move(1)

    // Track: white, hairline border, soft shadow underneath.
    Rectangle {
        anchors.fill: parent
        radius: height / 2
        color: Theme.bgSurface
        border.width: root.borderW
        border.color: Theme.borderDefault
        layer.enabled: true
        layer.effect: MultiEffect {
            shadowEnabled: true
            shadowColor: Qt.rgba(0.055, 0.067, 0.086, 0.10)
            shadowVerticalOffset: 3
            shadowBlur: 0.5
        }
    }

    // The one dark pill under the current tab, with its own small shadow.
    SelectionTrack {
        id: pillTrack
        key: root.shownIndex
        animate: root.animate
        squeeze: 0.10
        targetStart: root.shownTab ? row.x + root.shownTab.x : 0
        targetEnd: root.shownTab ? row.x + root.shownTab.x + root.shownTab.width : 0
    }
    Rectangle {
        readonly property real thick: root.tabH * pillTrack.crossScale
        visible: root.shownTab !== null
        x: pillTrack.start
        width: pillTrack.length
        y: row.y + (root.tabH - thick) / 2
        height: thick
        radius: height / 2
        color: Theme.primary
        layer.enabled: true
        layer.effect: MultiEffect {
            shadowEnabled: true
            shadowColor: Qt.rgba(0.055, 0.067, 0.086, 0.30)
            shadowVerticalOffset: 3
            shadowBlur: 0.4
        }
    }

    Row {
        id: row
        x: root.borderW + root.inset
        y: root.borderW + root.inset
        spacing: root.gap

        Repeater {
            id: rep
            model: root.model
            delegate: Item {
                id: tab
                required property string modelData
                required property int index
                readonly property bool current: index === root.shownIndex
                readonly property bool usable: root.enabledAt(index)
                width: label.implicitWidth + 2 * root.tabPadX
                height: root.tabH
                opacity: usable || current ? 1 : 0.4

                Text {
                    id: label
                    anchors.centerIn: parent
                    text: tab.modelData
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsControl
                    font.weight: Theme.weightMedium
                    color: tab.current ? Theme.textOnPrimary
                        : (hover.hovered && tab.usable ? Theme.textPrimary : Theme.textSecondary)
                    Behavior on color {
                        enabled: root.animate
                        ColorAnimation { duration: root.duration; easing.type: Easing.Bezier; easing.bezierCurve: root.curve }
                    }
                }

                MouseArea {
                    anchors.fill: parent
                    enabled: tab.usable
                    cursorShape: tab.usable && !tab.current ? Qt.PointingHandCursor : Qt.ArrowCursor
                    onClicked: root.select(tab.index)
                    HoverHandler { id: hover }
                }
            }
        }
    }

    FocusRing {
        target: root
        targetRadius: root.height / 2
        shown: root.activeFocus
    }
}

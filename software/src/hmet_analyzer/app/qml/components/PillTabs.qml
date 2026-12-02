import QtQuick
import QtQuick.Effects
import HmetItems
import Theme

// Pill tabs for a page header: one rounded white track holding a row of rounded
// tabs; the current tab is dark with white text. Modelled on the Uiverse
// "cir-tabs" the user picked. Both the track and the tabs are fully rounded, and
// the tab radius is the track radius minus the inset, so the corners run parallel.
// Changing tabs fades the dark background, text colour and shadow (220 ms, ease out).
// Controlled: it never sets currentIndex itself; the page sets it.
//   PillTabs { model: [qsTr("A"), qsTr("B")]; currentIndex: 0; onActivated: (i) => ... }
// Pages that share one tab group across separate engines (the Epoch pages) pass
// `active` (the page is on screen) and a `memoKey`: when the page becomes active
// the tabs start at the previous page's tab and fade to their own.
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
    readonly property int duration: 220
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
    // Start at the previous page's tab without animation, then fade to our own.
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
        root.animate = true
        Qt.callLater(() => { root.shownIndex = Qt.binding(() => root.currentIndex) })
    }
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

    Row {
        id: row
        x: root.borderW + root.inset
        y: root.borderW + root.inset
        spacing: root.gap

        Repeater {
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

                // Dark background of the current tab, with its own small shadow.
                Rectangle {
                    anchors.fill: parent
                    radius: height / 2
                    color: Theme.primary
                    opacity: tab.current ? 1 : 0
                    layer.enabled: true
                    layer.effect: MultiEffect {
                        shadowEnabled: true
                        shadowColor: Qt.rgba(0.055, 0.067, 0.086, 0.30)
                        shadowVerticalOffset: 3
                        shadowBlur: 0.4
                    }
                    Behavior on opacity {
                        enabled: root.animate
                        NumberAnimation { duration: root.duration; easing.type: Easing.Bezier; easing.bezierCurve: root.curve }
                    }
                }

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

import QtQuick
import Theme

// Underline tabs (sheet .tabs / .tab). 24 px gaps, fsBody 500, active primary 600.
//   Tabs { model: ["Overview", "Recordings", {text: "Export", disabled: true}, {text: "Runs", count: 3}]
//          currentIndex: 0; onActivated: (i) => ... }
Item {
    id: root

    // Strings or objects {text, disabled, count}.
    property var model: []
    property int currentIndex: 0
    signal activated(int index)

    readonly property int tabHeight: 39
    height: 40
    width: tabsRow.width
    activeFocusOnTab: true

    function labelOf(d) { return typeof d === "string" ? d : (d && d.text !== undefined ? String(d.text) : "") }
    function countOf(d) { return (d && typeof d === "object" && d.count !== undefined) ? d.count : "" }
    function disabledAt(i) {
        const d = root.model[i]
        return !!(d && typeof d === "object" && d.disabled === true)
    }
    function select(i) {
        if (i < 0 || i >= (root.model ? root.model.length : 0) || disabledAt(i)) return
        if (i === root.currentIndex) return
        root.currentIndex = i
        root.activated(i)
    }
    function move(step) {
        const n = root.model ? root.model.length : 0
        let i = root.currentIndex
        for (let k = 0; k < n; ++k) {
            i = (i + step + n) % n
            if (!disabledAt(i)) { select(i); return }
        }
    }
    // Current tab delegate, used by the sliding underline (A6).
    property Item cur: null
    function refreshCur() { cur = tabRep.itemAt(root.currentIndex) }
    onCurrentIndexChanged: refreshCur()

    Keys.onLeftPressed: move(-1)
    Keys.onRightPressed: move(1)

    Row {
        id: tabsRow
        spacing: Theme.sp6
        height: root.tabHeight

        Repeater {
            id: tabRep
            model: root.model
            onCountChanged: root.refreshCur()

            delegate: Item {
                id: tab
                required property var modelData
                required property int index

                readonly property bool isCurrent: index === root.currentIndex
                readonly property bool isDisabled: root.disabledAt(index)
                readonly property bool hovered: hover.hovered && !isDisabled

                width: labelRow.width
                height: root.tabHeight
                opacity: isDisabled ? 0.45 : 1

                HoverHandler { id: hover; enabled: !tab.isDisabled }
                TapHandler {
                    enabled: !tab.isDisabled
                    onTapped: root.select(tab.index)
                }

                Row {
                    id: labelRow
                    y: 8
                    spacing: 6

                    Text {
                        text: root.labelOf(tab.modelData)
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsBody
                        font.weight: tab.isCurrent ? Theme.weightSemibold : Theme.weightMedium
                        color: tab.isCurrent ? Theme.primary : (tab.hovered ? Theme.textPrimary : Theme.textSecondary)
                    }
                    Rectangle {
                        visible: root.countOf(tab.modelData) !== ""
                        width: Math.max(18, countText.implicitWidth + 10)
                        height: 18
                        radius: 9
                        y: 1
                        color: tab.isCurrent ? Theme.primarySubtle : Theme.bgSubtle
                        Text {
                            id: countText
                            anchors.centerIn: parent
                            text: root.countOf(tab.modelData)
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            font.weight: Font.DemiBold
                            font.features: { "tnum": 1 }
                            color: tab.isCurrent ? Theme.primary : Theme.textMuted
                        }
                    }
                }
            }
        }
    }

    // Bottom 1 px border line.
    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        y: root.tabHeight
        height: 1
        color: Theme.borderDefault
    }

    // A6 single underline: slides and resizes to the active tab.
    Rectangle {
        id: indicator
        y: root.tabHeight - 1
        height: 2
        radius: 1
        color: Theme.primary
        visible: root.cur !== null
        x: root.cur ? root.cur.x : 0
        width: root.cur ? root.cur.width : 0
        Behavior on x {
            enabled: indicator.visible
            NumberAnimation { duration: Theme.motion.base; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard }
        }
        Behavior on width {
            enabled: indicator.visible
            NumberAnimation { duration: Theme.motion.base; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard }
        }
    }

    FocusRing {
        target: root
        targetRadius: 0
        shown: root.activeFocus
    }

    Component.onCompleted: refreshCur()
}

import QtQuick
import Theme

// Page-level guard hint: shown when an action is blocked by the workflow. It frames the
// item the user has to deal with first (`target`), points at it and explains why.
// Unlike the onboarding tour it is never switched off by "Don't show again".
//
// One GuardHint per page, bound to the page view-model (PageViewModel guard API):
//     GuardHint {
//         vm: root.vm
//         target: root.vm.guardKey === "x" ? someItem : null
//         recordList: root.vm.guardKey === "select_records" ? recordList : null
//     }
// `recordList` frames a RecordList's rows and tints its checkbox column.
// `focusRect` (target coordinates) frames only part of the target;
// `accentRect` (target coordinates) tints a strip inside it.
Item {
    id: root

    property var vm: null
    property Item recordList: null
    property Item target: null
    // recordList wins over target, so pages can bind both by guard key.
    readonly property Item _item: recordList ? recordList : target
    property bool shown: vm ? vm.guardVisible : false
    property string title: vm ? vm.guardTitle : ""
    property string message: vm ? vm.guardMessage : ""
    property string actionLabel: vm ? vm.guardActionLabel : ""
    property string placement: "auto"
    property rect focusRect: recordList
        ? Qt.rect(0, recordList.rowsY, recordList.width, recordList.rowsHeight) : Qt.rect(0, 0, 0, 0)
    property rect accentRect: recordList
        ? Qt.rect(recordList.checkColumnX, recordList.rowsY, recordList.checkColumnWidth, recordList.rowsHeight)
        : Qt.rect(0, 0, 0, 0)

    signal dismissed()
    signal actionTriggered()

    onDismissed: if (root.vm) root.vm.dismissGuard()
    onActionTriggered: if (root.vm) root.vm.triggerGuardAction()

    anchors.fill: parent
    z: 40

    property rect _rect: Qt.rect(0, 0, 0, 0)
    property rect _accent: Qt.rect(0, 0, 0, 0)
    readonly property real _pad: 6

    function _measure() {
        if (!root._item || !root._item.visible || root._item.width <= 0) {
            root._rect = Qt.rect(0, 0, 0, 0)
            root._accent = Qt.rect(0, 0, 0, 0)
            return
        }
        const sub = root.focusRect.width > 0 && root.focusRect.height > 0
        const p = root._item.mapToItem(root, sub ? root.focusRect.x : 0, sub ? root.focusRect.y : 0)
        const w = sub ? root.focusRect.width : root._item.width
        const h = sub ? root.focusRect.height : root._item.height
        if (root.accentRect.width > 0 && root.accentRect.height > 0) {
            const a = root._item.mapToItem(root, root.accentRect.x, root.accentRect.y)
            const ar = Qt.rect(a.x, a.y, root.accentRect.width, root.accentRect.height)
            if (ar.x !== _accent.x || ar.y !== _accent.y || ar.width !== _accent.width || ar.height !== _accent.height)
                root._accent = ar
        } else if (_accent.width > 0) {
            root._accent = Qt.rect(0, 0, 0, 0)
        }
        // Keep the ring inside the page for items touching its edge.
        const x0 = Math.max(2, p.x - _pad)
        const y0 = Math.max(2, p.y - _pad)
        const x1 = Math.min(root.width - 2, p.x + w + _pad)
        const y1 = Math.min(root.height - 2, p.y + h + _pad)
        const r = Qt.rect(x0, y0, Math.max(0, x1 - x0), Math.max(0, y1 - y0))
        if (r.x !== _rect.x || r.y !== _rect.y || r.width !== _rect.width || r.height !== _rect.height)
            root._rect = r
    }

    onShownChanged: if (shown) _measure()
    on_ItemChanged: _measure()
    onFocusRectChanged: _measure()
    onAccentRectChanged: _measure()
    onWidthChanged: _measure()
    onHeightChanged: _measure()

    // Follows panels that animate open or collapse while the hint is up.
    Timer {
        interval: 120
        repeat: true
        running: root.shown
        onTriggered: root._measure()
    }

    Keys.onEscapePressed: root.dismissed()

    // Drawn under the mask: it shows through the clear hole around the target.
    Rectangle {
        x: root._accent.x
        y: root._accent.y
        width: root._accent.width
        height: root._accent.height
        visible: width > 0
        radius: Theme.rSm
        color: Theme.primarySubtle
        border.width: 1
        border.color: Theme.primaryBorder
        opacity: root.shown ? 0.7 : 0
        Behavior on opacity { NumberAnimation { duration: Theme.motion.fast } }
    }

    SpotlightHint {
        anchors.fill: parent
        shown: root.shown
        targetRect: root._rect
        hasTarget: root._rect.width > 0
        placement: root.placement
        dimColor: Qt.rgba(0.0588, 0.0902, 0.1647, 0.30)
        arrowColor: Theme.primary
        onBackgroundClicked: root.dismissed()

        bubble.mode: "guard"
        bubble.title: root.title
        bubble.body: root.message
        bubble.actionLabel: root.actionLabel
        onDismissRequested: root.dismissed()
        onActionRequested: root.actionTriggered()
    }
}

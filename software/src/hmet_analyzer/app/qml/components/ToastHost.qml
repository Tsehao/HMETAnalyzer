import QtQuick
import Theme

// Top-right toast stack (D12). Anchor it inside its parent:
//   ToastHost { id: toasts; anchors.top: parent.top; anchors.right: parent.right; anchors.margins: 16 }
//   toasts.show("success", "Mapping finished", "SYNC-4 · 3 AOIs written")
// Newest on top, at most 4. Each toast slides in from the top-right (12 px) and fades (page).
// Auto-hides after Theme.motion.toastHide unless hovered; then fades out fast and is removed.
Item {
    id: root

    property int maxToasts: 4
    property int _nextId: 1

    width: 360
    height: stack.height
    // Top-right of the parent by default; anchors (as documented above) override this.
    x: parent ? parent.width - width - Theme.sp4 : 0
    y: Theme.sp4
    z: 1000

    ListModel { id: toastModel }

    function show(tone, title, text) {
        toastModel.insert(0, { tid: _nextId, tone: tone, title: title, text: text })
        _nextId += 1
        while (toastModel.count > maxToasts)
            toastModel.remove(toastModel.count - 1)
    }
    function removeById(tid) {
        for (let i = 0; i < toastModel.count; ++i) {
            if (toastModel.get(i).tid === tid) {
                toastModel.remove(i)
                return
            }
        }
    }

    Column {
        id: stack
        width: root.width
        spacing: Theme.sp2

        Repeater {
            model: toastModel

            delegate: Item {
                id: slot
                required property int tid
                required property string tone
                required property string title
                required property string text

                property bool dismissing: false

                width: root.width
                height: card.height
                opacity: 0
                transform: Translate { id: move; x: 12; y: -12 }

                function dismiss() {
                    if (dismissing) return
                    dismissing = true
                    exitAnim.start()
                }

                // D12 enter: slide from top-right 12 px + fade (page)
                ParallelAnimation {
                    id: enterAnim
                    running: true
                    NumberAnimation {
                        target: slot; property: "opacity"; from: 0; to: 1
                        duration: Theme.motion.page; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
                    }
                    NumberAnimation {
                        target: move; property: "x"; from: 12; to: 0
                        duration: Theme.motion.page; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
                    }
                    NumberAnimation {
                        target: move; property: "y"; from: -12; to: 0
                        duration: Theme.motion.page; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
                    }
                }

                // Fade out fast, then remove from the model
                SequentialAnimation {
                    id: exitAnim
                    NumberAnimation {
                        target: slot; property: "opacity"; to: 0
                        duration: Theme.motion.fast; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
                    }
                    ScriptAction { script: root.removeById(slot.tid) }
                }

                HoverHandler { id: hover }

                // Auto-hide: paused while hovered
                Timer {
                    interval: Theme.motion.toastHide
                    running: !hover.hovered && !slot.dismissing
                    onTriggered: slot.dismiss()
                }

                Toast {
                    id: card
                    tone: slot.tone
                    title: slot.title
                    text: slot.text
                    onCloseRequested: slot.dismiss()
                }
            }
        }
    }
}

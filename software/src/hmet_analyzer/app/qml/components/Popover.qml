import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Effects
import Theme

// Popover: generic floating surface (Basic Popup restyled, sheet .pop).
// Declare it inside the trigger, or set `parent` to the trigger item. `align` picks the trigger
// edge it lines up with ("left" | "right"); `gap` is the distance below the trigger.
// Children go into `content` (default property).
// B6: open = fade + scale 0.98 -> 1 from the anchor side (base, standard); close = 120 ms (fast, accelerate).
Popup {
    id: root

    property string align: "left"
    property real gap: 4
    default property alias content: body.data

    padding: Theme.sp1
    modal: false
    focus: false
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
    transformOrigin: align === "right" ? Popup.TopRight : Popup.Top
    x: parent ? (align === "right" ? parent.width - width : 0) : 0
    y: parent ? parent.height + gap : 0

    background: Rectangle {
        color: Theme.bgSurface
        border.width: 1
        border.color: Theme.borderDefault
        radius: Theme.rMd
        layer.enabled: true
        layer.effect: MultiEffect {
            shadowEnabled: true
            shadowColor: Theme.shadowPopover.color
            shadowVerticalOffset: Theme.shadowPopover.y
            shadowBlur: 0.5
        }
    }

    // B6 open
    enter: Transition {
        ParallelAnimation {
            NumberAnimation {
                property: "opacity"; from: 0; to: 1
                duration: Theme.motion.base
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
            }
            NumberAnimation {
                property: "scale"; from: 0.98; to: 1
                duration: Theme.motion.base
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
            }
        }
    }

    // B6 close (120 ms, accelerate)
    exit: Transition {
        NumberAnimation {
            property: "opacity"; to: 0
            duration: Theme.motion.fast
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
        }
    }

    contentItem: Item {
        id: body
        implicitWidth: childrenRect.width
        implicitHeight: childrenRect.height
    }
}

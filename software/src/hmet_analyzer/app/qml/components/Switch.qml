import QtQuick
import Theme

// Switch (sheet .switch): 36 x 20 track, 16 px knob with 2 px inset.
// B4: the knob slides and the track colour crossfades (base, standard). `text` sits to the right.
Item {
    id: root

    property bool checked: false
    property string text: ""

    // Gallery hooks
    property bool forceHover: false
    property bool forceFocus: false

    readonly property bool hot: enabled && (hover.hovered || forceHover)

    signal toggled(bool checked)

    function flip() {
        checked = !checked
        toggled(checked)
    }

    implicitWidth: track.width + (label.visible ? 8 + label.implicitWidth : 0)
    implicitHeight: 20
    width: implicitWidth
    height: implicitHeight
    activeFocusOnTab: true
    opacity: enabled ? 1 : 0.45

    Keys.onSpacePressed: root.flip()

    HoverHandler {
        id: hover
        enabled: root.enabled
    }
    TapHandler {
        enabled: root.enabled
        onTapped: root.flip()
    }

    Rectangle {
        id: track
        x: 0
        y: 0
        width: 36
        height: 20
        radius: height / 2
        color: root.checked ? (root.hot ? Theme.primaryHover : Theme.primary)
            : (root.hot ? Theme.textMuted : Theme.borderStrong)
        // B4 track colour crossfade
        Behavior on color {
            ColorAnimation {
                duration: Theme.motion.base
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
            }
        }

        Rectangle {
            id: knob
            width: 16
            height: 16
            radius: height / 2
            y: 2
            // B4 knob slide
            x: root.checked ? track.width - width - 2 : 2
            color: Theme.bgSurface
            Behavior on x {
                NumberAnimation {
                    duration: Theme.motion.base
                    easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
                }
            }
        }

        FocusRing {
            target: track
            shown: root.activeFocus || root.forceFocus
            targetRadius: 10
        }
    }

    Text {
        id: label
        x: track.width + 8
        anchors.verticalCenter: parent.verticalCenter
        visible: root.text !== ""
        text: root.text
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsControl
        font.weight: Theme.weightMedium
        color: Theme.textPrimary
    }
}

import QtQuick
import Theme

// Selection card for the batch download dialog (draft: .flip). A 104 px card that flips around its
// Y axis (360 ms x 1.2, emphasized easing) from a white front with an empty check box to a graphite
// back with a white box and a tick. The tick draws once the flip has passed halfway.
// The dialog owns the selection: it sets `checked` (instantly or on a stagger) and listens to
// `toggled()`. Space and Enter toggle; the card is a keyboard check box for assistive technology.
Item {
    id: root

    property string cardKey: ""
    property string name: ""
    property string usage: ""
    property string sizeText: ""
    // Badge text: the restriction when the item has one, otherwise its licence.
    property string badgeText: ""
    property bool restricted: false
    property bool checked: false
    // False for the illustration in the setup tour: no clicks, no focus.
    property bool interactive: true

    signal toggled()

    readonly property int _flipMs: Theme.dur(Math.round(Theme.motion.emphasis * 1.2))

    implicitWidth: 240
    implicitHeight: 104
    height: 104
    activeFocusOnTab: interactive

    Accessible.role: Accessible.CheckBox
    Accessible.name: root.name + ", " + root.usage + ", " + root.badgeText + ", " + root.sizeText
    Accessible.checkable: true
    Accessible.checked: root.checked
    Accessible.onPressAction: root.toggled()

    function activate() {
        if (interactive)
            root.toggled()
    }

    Keys.onSpacePressed: (event) => { root.activate(); event.accepted = true }
    Keys.onReturnPressed: (event) => { root.activate(); event.accepted = true }
    Keys.onEnterPressed: (event) => { root.activate(); event.accepted = true }

    TapHandler {
        enabled: root.interactive
        onTapped: root.toggled()
    }
    HoverHandler {
        id: hover
        enabled: root.interactive
        cursorShape: Qt.PointingHandCursor
    }
    FocusRing {
        target: flip
        shown: root.activeFocus
        targetRadius: Theme.rMd
    }

    // Tick timing: draws after half the flip, so it shows on the back face only.
    SequentialAnimation {
        id: tickOn
        PauseAnimation { duration: root._flipMs / 2 }
        NumberAnimation {
            target: tick; property: "progress"; to: 1
            duration: Theme.dur(Theme.motion.base)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
    }
    SequentialAnimation {
        id: tickOff
        PauseAnimation { duration: root._flipMs / 2 }
        NumberAnimation { target: tick; property: "progress"; to: 0; duration: 0 }
    }

    onCheckedChanged: {
        if (checked) {
            tickOff.stop()
            tickOn.restart()
        } else {
            tickOn.stop()
            tickOff.restart()
        }
    }
    Component.onCompleted: tick.progress = checked ? 1 : 0

    Flipable {
        id: flip
        anchors.fill: parent
        transform: Rotation {
            id: turn
            origin.x: flip.width / 2
            origin.y: flip.height / 2
            axis { x: 0; y: 1; z: 0 }
            angle: root.checked ? 180 : 0
            Behavior on angle {
                NumberAnimation {
                    duration: root._flipMs
                    easing.type: Easing.Bezier
                    easing.bezierCurve: Theme.easing.emphasized
                }
            }
        }

        front: Rectangle {
            width: flip.width
            height: flip.height
            radius: Theme.rMd
            color: hover.hovered ? Theme.bgCanvas : Theme.bgSurface
            border.width: 1
            border.color: hover.hovered ? Theme.borderStrong : Theme.borderDefault
            Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

            Text {
                id: frontName
                x: 12
                y: 12
                width: parent.width - 12 - 26 - 12
                text: root.name
                elide: Text.ElideRight
                maximumLineCount: 1
                color: Theme.textPrimary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
                font.weight: Font.DemiBold
            }
            Text {
                x: 12
                y: 12 + frontName.implicitHeight + 2
                width: parent.width - 12 - 26
                text: root.usage
                elide: Text.ElideRight
                maximumLineCount: 1
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            }
            // Check box (top right)
            Rectangle {
                x: parent.width - 12 - 18
                y: 12
                width: 18
                height: 18
                radius: Theme.rXs
                color: Theme.bgSurface
                border.width: 1.5
                border.color: hover.hovered ? Theme.textSecondary : Theme.borderStrong
                Behavior on border.color { ColorAnimation { duration: Theme.motion.fast } }
            }
            // Footer: badge on the left, size on the right (plain anchors: a Row cannot anchor its children)
            Item {
                x: 12
                y: parent.height - 12 - 22
                width: parent.width - 24
                height: 22
                Badge {
                    id: frontBadge
                    anchors.left: parent.left
                    anchors.verticalCenter: parent.verticalCenter
                    text: badgeFit.elidedText
                    tone: root.restricted ? "info" : "neutral"
                    borderColor: root.restricted ? Theme.primaryBorder : "transparent"
                }
                Text {
                    id: frontSize
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.sizeText
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    font.features: { "tnum": 1 }
                }
            }
        }

        back: Rectangle {
            width: flip.width
            height: flip.height
            radius: Theme.rMd
            color: hover.hovered ? Theme.primaryHover : Theme.primary
            border.width: 1
            border.color: color
            Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

            Text {
                id: backName
                x: 12
                y: 12
                width: parent.width - 12 - 26 - 12
                text: root.name
                elide: Text.ElideRight
                maximumLineCount: 1
                color: Theme.textOnPrimary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
                font.weight: Font.DemiBold
            }
            Text {
                x: 12
                y: 12 + backName.implicitHeight + 2
                width: parent.width - 12 - 26
                text: root.usage
                elide: Text.ElideRight
                maximumLineCount: 1
                color: Qt.rgba(1, 1, 1, 0.8)
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            }
            // Check box with its tick (top right)
            Rectangle {
                x: parent.width - 12 - 18
                y: 12
                width: 18
                height: 18
                radius: Theme.rXs
                color: Theme.textOnPrimary
                CheckMark {
                    id: tick
                    anchors.fill: parent
                    anchors.margins: 3
                    color: Theme.primary
                    lineWidth: 2
                    animated: false
                }
            }
            Item {
                x: 12
                y: parent.height - 12 - 22
                width: parent.width - 24
                height: 22
                Badge {
                    anchors.left: parent.left
                    anchors.verticalCenter: parent.verticalCenter
                    text: badgeFit.elidedText
                    tone: "neutral"
                    fgColor: Theme.textOnPrimary
                    tintColor: Qt.rgba(1, 1, 1, 0.14)
                }
                Text {
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.sizeText
                    color: Qt.rgba(1, 1, 1, 0.9)
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    font.features: { "tnum": 1 }
                }
            }
        }
    }

    // Badge text is cut with an ellipsis so a long restriction never pushes the size out of the card.
    TextMetrics {
        id: badgeFit
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsMicro
        font.weight: Font.DemiBold
        text: root.badgeText
        elide: Text.ElideRight
        // The badge adds 16 px of padding around its text, so the text gets 16 px less.
        elideWidth: Math.max(40, root.width - 24 - frontSize.implicitWidth - 6 - 16)
    }
}

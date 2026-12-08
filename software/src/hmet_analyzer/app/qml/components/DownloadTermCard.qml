import QtQuick
import QtQuick.Layouts
import Theme
import components

// Expandable terms card for the batch download dialog (draft: .term). The header shows the name and
// badges (restriction, licence, size) with a chevron. The body folds open over `Theme.motion.page`
// and shows the summary, the method, the source (mono, wraps) and the link buttons.
// Space and Enter on the header toggle it. Links leave through `linkActivated(url)`.
Rectangle {
    id: root

    property string name: ""
    property string license: ""
    property string sizeText: ""
    property var restrictions: []
    property bool restricted: false
    property string summary: ""
    property string method: ""
    property string source: ""
    property var links: []
    property bool expanded: false
    // False for the setup-tour illustration: no clicks, no focus.
    property bool interactive: true

    signal linkActivated(string url)

    function toggle() {
        root.expanded = !root.expanded
    }

    implicitWidth: 320
    implicitHeight: head.height + bodyClip.height
    width: parent ? parent.width : implicitWidth
    height: implicitHeight
    radius: Theme.rMd
    color: root.expanded ? Theme.bgSurface : Theme.bgCanvas
    border.width: 1
    border.color: headHover.hovered ? Theme.borderStrong : Theme.borderDefault
    Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

    // Header (the whole row toggles).
    Item {
        id: head
        width: root.width
        height: headCol.implicitHeight + 24
        activeFocusOnTab: root.interactive
        Accessible.role: Accessible.Button
        Accessible.name: root.name
        Accessible.onPressAction: root.toggle()
        Keys.onSpacePressed: (event) => { root.toggle(); event.accepted = true }
        Keys.onReturnPressed: (event) => { root.toggle(); event.accepted = true }

        HoverHandler {
            id: headHover
            cursorShape: Qt.PointingHandCursor
        }
        TapHandler { enabled: root.interactive; onTapped: root.toggle() }
        FocusRing {
            target: head
            shown: head.activeFocus
            targetRadius: Theme.rMd
        }

        RowLayout {
            x: 12
            y: 12
            width: head.width - 24
            spacing: 10

            Column {
                id: headCol
                Layout.fillWidth: true
                spacing: 6
                Text {
                    width: parent.width
                    text: root.name
                    elide: Text.ElideRight
                    maximumLineCount: 1
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Font.DemiBold
                }
                Flow {
                    width: parent.width
                    spacing: 6
                    Repeater {
                        model: root.restrictions
                        delegate: Badge {
                            required property var modelData
                            text: modelData
                            tone: "info"
                            borderColor: Theme.primaryBorder
                        }
                    }
                    Badge {
                        visible: root.license !== ""
                        text: root.license
                        tone: "neutral"
                    }
                    Badge {
                        text: root.sizeText
                        tone: "neutral"
                    }
                }
            }

            Icon {
                Layout.alignment: Qt.AlignTop
                name: "chev-down"
                size: 14
                color: Theme.textSecondary
                rotation: root.expanded ? 180 : 0
                Behavior on rotation {
                    NumberAnimation {
                        duration: Theme.dur(Theme.motion.base)
                        easing.type: Easing.Bezier
                        easing.bezierCurve: Theme.easing.standard
                    }
                }
            }
        }
    }

    // Body: folds over the page transition duration.
    Item {
        id: bodyClip
        y: head.height
        width: root.width
        clip: true
        height: root.expanded ? bodyCol.implicitHeight : 0
        Behavior on height {
            NumberAnimation {
                duration: Theme.dur(Theme.motion.page)
                easing.type: Easing.Bezier
                easing.bezierCurve: Theme.easing.standard
            }
        }

        // M10: the terms fade in once the height is half open and out early on close.
        ContentReveal {
            target: bodyCol
            shown: root.expanded
            duration: Theme.motion.page
        }

        Column {
            id: bodyCol
            x: 12
            y: 0
            width: bodyClip.width - 24
            spacing: 8

            Text {
                width: parent.width
                text: root.summary
                wrapMode: Text.WordWrap
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
                lineHeight: Theme.lhNormal
            }
            Text {
                width: parent.width
                text: qsTr("Method: %1").arg(root.method)
                wrapMode: Text.WordWrap
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            }
            Text {
                width: parent.width
                text: qsTr("Source: %1").arg(root.source)
                wrapMode: Text.WrapAnywhere
                color: Theme.textSecondary
                font.family: Theme.fontMono
                font.pixelSize: Theme.fsMicro
            }
            Flow {
                width: parent.width
                spacing: 6
                Repeater {
                    model: root.links
                    delegate: Button {
                        required property var modelData
                        variant: "secondary"
                        size: "sm"
                        icon: "file"
                        text: modelData.label
                        onClicked: root.linkActivated(modelData.url)
                    }
                }
            }
            Item { width: 1; height: 4 }
        }
    }
}

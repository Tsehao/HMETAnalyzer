import QtQuick
import QtQuick.Controls.Basic
import Theme

// Component gallery window. Sections are separate files owned by each component batch.
Window {
    id: win
    width: galleryWidth
    height: galleryHeight
    visible: true
    color: Theme.bgCanvas
    title: "HMET Analyzer — QML component gallery"

    readonly property var sections: [
        { key: "controls", title: "Controls", file: "SectionControls.qml" },
        { key: "structure", title: "Structure, navigation, feedback", file: "SectionStructure.qml" },
        { key: "data", title: "Progress and data", file: "SectionData.qml" },
        { key: "media", title: "Media", file: "SectionMedia.qml" }
    ]

    Rectangle {
        id: bar
        anchors { left: parent.left; right: parent.right; top: parent.top }
        height: Theme.topbarH
        color: Theme.bgSurface
        Rectangle { anchors { left: parent.left; right: parent.right; bottom: parent.bottom } height: 1; color: Theme.borderDefault }

        Text {
            anchors { left: parent.left; leftMargin: Theme.sp6; verticalCenter: parent.verticalCenter }
            text: "Component gallery"
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsSection
            font.weight: Font.DemiBold
            color: Theme.textPrimary
        }

        // Reduce-motion toggle (plain, so the gallery works before Switch.qml exists).
        Row {
            anchors { right: parent.right; rightMargin: Theme.sp6; verticalCenter: parent.verticalCenter }
            spacing: Theme.sp2
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: "Reduce motion"
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
                color: Theme.textSecondary
            }
            Rectangle {
                id: rmTrack
                width: 36; height: 20; radius: 10
                anchors.verticalCenter: parent.verticalCenter
                color: Theme.reduceMotion ? Theme.primary : Theme.borderStrong
                Rectangle {
                    width: 16; height: 16; radius: 8; y: 2
                    x: Theme.reduceMotion ? 18 : 2
                    color: Theme.bgSurface
                }
                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: Theme.reduceMotion = !Theme.reduceMotion
                }
            }
        }
    }

    ScrollView {
        id: scroll
        anchors { left: parent.left; right: parent.right; top: bar.bottom; bottom: parent.bottom }
        contentWidth: availableWidth
        clip: true

        Column {
            width: scroll.availableWidth
            padding: Theme.sp6
            spacing: Theme.sp6

            Repeater {
                model: win.sections.filter(s => gallerySection === "all" || gallerySection === s.key)
                delegate: Column {
                    required property var modelData
                    width: scroll.availableWidth - 2 * Theme.sp6
                    spacing: Theme.sp3
                    Text {
                        text: modelData.title
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCardTitle
                        font.weight: Font.DemiBold
                        color: Theme.textPrimary
                    }
                    Loader {
                        width: parent.width
                        source: Qt.resolvedUrl(modelData.file)
                    }
                }
            }
        }
    }
}

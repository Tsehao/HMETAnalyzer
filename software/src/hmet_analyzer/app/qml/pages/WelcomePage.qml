import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import HmetItems
import Theme
import components

// Welcome / Launch page (Q5.13, T4 standalone launch surface without sidebar).
Rectangle {
    id: root

    required property var vm

    color: Theme.bgCanvas

    // Decorative hero, scaled to the space right of the main column.
    Item {
        id: heroArea
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.leftMargin: 548
        anchors.rightMargin: 24
        anchors.topMargin: 16
        anchors.bottomMargin: 16
        readonly property real fit: Math.min(1.3, width / hero.implicitWidth, height / hero.implicitHeight)
        visible: fit >= 0.45

        WelcomeHero {
            id: hero
            anchors.centerIn: parent
            width: implicitWidth
            height: implicitHeight
            scale: heroArea.fit
            assetsUrl: root.vm.heroAssetsUrl
            active: root.vm.pageVisible && !root.vm.opening
        }
    }

    // Left main column
    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: 64
        anchors.rightMargin: 64
        anchors.topMargin: 44
        anchors.bottomMargin: 36
        spacing: 0

        // Top brand bar
        RowLayout {
            spacing: Theme.sp2
            Rectangle {
                width: 28
                height: 28
                radius: Theme.rMd
                color: Theme.textPrimary
                Image {
                    visible: root.vm.logoImageUrl !== ""
                    source: root.vm.logoImageUrl
                    anchors.centerIn: parent
                    width: 18
                    height: 18
                    fillMode: Image.PreserveAspectFit
                }
            }
            Text {
                text: "HMET."
                color: Theme.textPrimary
                font.family: Theme.fontFamily
                font.pixelSize: 16
                font.weight: Font.Bold
            }
        }

        Item { Layout.preferredHeight: 52 }

        // Version pill
        Badge {
            text: root.vm.appVersionDisplay
            tone: "info"
        }

        Item { Layout.preferredHeight: Theme.sp3 }

        // Hero title
        Text {
            text: "HMET\nAnalyzer."
            color: Theme.textPrimary
            font.family: Theme.fontFamily
            font.pixelSize: 48
            font.weight: Font.Bold
            lineHeight: 1.08
        }

        Item { Layout.preferredHeight: Theme.sp3 }

        Text {
            Layout.maximumWidth: 420
            wrapMode: Text.WordWrap
            text: qsTr("Head-mounted eye-tracking analysis platform: events, scene sync, AOI mapping and epoch statistics in one project.")
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsBody
            lineHeight: 1.45
        }

        Item { Layout.preferredHeight: Theme.sp5 }

        // Primary CTA row
        RowLayout {
            spacing: Theme.sp3
            Button {
                id: newProjectButton
                text: qsTr("+ New project")
                variant: "primary"
                enabled: !root.vm.opening
                onClicked: root.vm.requestCreate()
            }
            Button {
                id: openProjectButton
                text: qsTr("Open project")
                variant: "secondary"
                icon: "folder"
                enabled: !root.vm.opening
                onClicked: root.vm.browseAndOpen()
            }
        }

        Item { Layout.preferredHeight: Theme.sp6 }

        // Recent projects header
        RowLayout {
            spacing: Theme.sp2
            Text {
                text: qsTr("Recent projects")
                color: Theme.textPrimary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsSection
                font.weight: Font.DemiBold
            }
            Text {
                text: qsTr("Last 3")
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            }
        }

        Item { Layout.preferredHeight: Theme.sp3 }

        // Recent projects list (max 3)
        Column {
            id: recentProjectsList
            Layout.preferredWidth: 460
            spacing: Theme.sp2

            Text {
                visible: root.vm.recentProjects.length === 0
                text: qsTr("No recent projects yet — create or open a project directory.")
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
            }

            Repeater {
                model: root.vm.recentProjects
                delegate: Rectangle {
                    required property var modelData
                    width: 460
                    height: 60
                    radius: Theme.rMd
                    color: recentMouse.containsMouse ? Theme.bgSubtle : Theme.bgSurface
                    border.width: 1
                    border.color: recentMouse.containsMouse ? Theme.primaryBorder : Theme.borderDefault

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: Theme.sp3
                        anchors.rightMargin: Theme.sp3
                        spacing: Theme.sp3

                        Rectangle {
                            width: 34
                            height: 34
                            radius: Theme.rMd
                            color: Theme.primarySubtle
                            Text {
                                anchors.centerIn: parent
                                text: modelData.initials
                                color: Theme.primary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                                font.weight: Font.Bold
                            }
                        }

                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text {
                                width: parent.width
                                text: modelData.name
                                elide: Text.ElideRight
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                                font.weight: Font.DemiBold
                            }
                            Text {
                                width: parent.width
                                text: modelData.path
                                elide: Text.ElideMiddle
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                            }
                        }

                        Text {
                            text: modelData.date
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                        Text {
                            text: "›"
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: 16
                        }
                    }

                    MouseArea {
                        id: recentMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        enabled: !root.vm.opening
                        onClicked: root.vm.openRecent(modelData.path)
                    }
                }
            }
        }

        Item { Layout.fillHeight: true }

        // Footer links
        RowLayout {
            spacing: Theme.sp4
            Text {
                id: settingsLink
                text: qsTr("Settings")
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: root.vm.openSettings()
                }
            }
            Text {
                text: qsTr("Documentation")
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            }
            Text {
                text: qsTr("Licenses")
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            }
        }
    }

    // Loading overlay card when opening a project.  Normally the card is drawn
    // by its own view so it keeps moving (app/qml/loading_overlay.py); this one
    // is the fallback when that view is unavailable.
    Rectangle {
        visible: root.vm.opening && !root.vm.loadingCardElsewhere
        anchors.fill: parent
        color: "#66FFFFFF"
        z: 10

        Card {
            anchors.centerIn: parent
            width: 380

            Column {
                width: parent.width
                spacing: Theme.sp3

                Text {
                    text: qsTr("Opening project")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsSection
                    font.weight: Font.DemiBold
                }
                Text {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: root.vm.stageText
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                }
                // The orbit is the card's only loading cue (no progress bar).
                Item {
                    width: parent.width
                    height: projectOrbit.height

                    OrbitLoader {
                        id: projectOrbit
                        anchors.horizontalCenter: parent.horizontalCenter
                    }
                }
            }
        }
    }

    // Onboarding tour anchors (app/viewmodels/guide/welcome.py).
    GuideTarget { key: "welcome.newProject"; target: newProjectButton }
    GuideTarget { key: "welcome.openProject"; target: openProjectButton }
    GuideTarget { key: "welcome.recent"; target: recentProjectsList }
    GuideTarget { key: "welcome.settings"; target: settingsLink }
}

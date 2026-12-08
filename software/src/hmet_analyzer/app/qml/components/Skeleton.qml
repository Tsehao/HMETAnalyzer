import QtQuick
import QtQuick.Window
import Theme

// Loading placeholder block (sheet .skel). A8: grey block with a soft left-to-right shimmer.
// Shimmer runs only while visible, not reduce-motion and the window is not minimised.
// When loaded becomes true the block crossfades (base) into the content slot.
//   Skeleton { width: 200; height: 32; loaded: root.dataReady }
//   Skeleton { width: 300; height: 80; loaded: true; Text { text: "Loaded value" } }
Item {
    id: root

    property bool loaded: false
    // Content shown once loaded (default slot).
    default property alias content: contentHost.data

    readonly property bool shimmerRunning: visible && !Theme.reduceMotion
                                           && (Window.window ? Window.window.visibility !== Window.Minimized : true)

    implicitWidth: 160
    implicitHeight: 16

    // Internal items go through data: so they are not captured by the default content slot.
    data: [
        Rectangle {
            id: block
            anchors.fill: parent
            radius: Theme.rSm
            color: Theme.bgSubtle
            clip: true
            opacity: root.loaded ? 0 : 1
            // A8 crossfade out
            Behavior on opacity {
                NumberAnimation { duration: Theme.fade(Theme.motion.base); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard }
            }

            Rectangle {
                id: band
                visible: root.shimmerRunning
                width: block.width * 0.5
                height: block.height
                gradient: Gradient {
                    orientation: Gradient.Horizontal
                    GradientStop { position: 0.0; color: Qt.rgba(1, 1, 1, 0) }
                    GradientStop { position: 0.5; color: Qt.rgba(1, 1, 1, 0.55) }
                    GradientStop { position: 1.0; color: Qt.rgba(1, 1, 1, 0) }
                }
                // A8 shimmer loop
                NumberAnimation on x {
                    running: root.shimmerRunning
                    from: -band.width
                    to: block.width
                    duration: Theme.motion.loopShimmer
                    loops: Animation.Infinite
                }
            }
        },
        Item {
            id: contentHost
            anchors.fill: parent
            opacity: root.loaded ? 1 : 0
            visible: opacity > 0
            // A8 crossfade in
            Behavior on opacity {
                NumberAnimation { duration: Theme.fade(Theme.motion.base); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard }
            }
        }
    ]
}

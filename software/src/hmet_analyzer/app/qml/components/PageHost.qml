import QtQuick
import Theme

// Hosts one page at a time (A4 page enter).
//   PageHost { page: pageA }   or   PageHost { source: "pages/Overview.qml" }
// On change the old page fades out (instant), is destroyed, then the new page fades in and rises 8 px
// (page, decelerate). No slide and no overlap; the new page takes input as soon as it is shown.
Item {
    id: root

    property Component page: null
    property url source: ""
    readonly property alias item: host.item

    clip: true

    Loader {
        id: host
        width: root.width
        height: root.height
        opacity: 1
        transform: Translate { id: rise; y: 0 }
    }

    function applyPage() {
        if (root.page) {
            host.source = ""
            host.sourceComponent = root.page
        } else {
            host.sourceComponent = null
            host.source = root.source
        }
    }

    function showPage() {
        const hasOld = host.item !== null
        if (!hasOld) {
            // First page: no transition, shown at once.
            applyPage()
            host.opacity = 1
            rise.y = 0
            return
        }
        swap.restart()
    }

    onPageChanged: showPage()
    onSourceChanged: showPage()
    Component.onCompleted: showPage()

    SequentialAnimation {
        id: swap
        // A4 old page out
        NumberAnimation {
            target: host
            property: "opacity"
            to: 0
            duration: Theme.fade(Theme.motion.instant)
            easing.type: Easing.Linear
        }
        ScriptAction { script: root.applyPage() }
        // A4 new page in: fade + rise 8 px
        ParallelAnimation {
            NumberAnimation {
                target: host
                property: "opacity"
                from: 0
                to: 1
                duration: Theme.fade(Theme.motion.page)
                easing.type: Easing.Bezier
                easing.bezierCurve: Theme.easing.decelerate
            }
            NumberAnimation {
                target: rise
                property: "y"
                from: 8
                to: 0
                duration: Theme.move(Theme.motion.page)
                easing.type: Easing.Bezier
                easing.bezierCurve: Theme.easing.decelerate
            }
        }
    }
}

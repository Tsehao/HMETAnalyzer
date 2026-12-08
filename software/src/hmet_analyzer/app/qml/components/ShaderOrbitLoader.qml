import QtQuick
import Theme

// OrbitLoader drawn by a shader (shaders/orbit.frag) and moved by a
// UniformAnimator.  The animator runs on the scene graph's render thread, so
// in a QQuickWindow with the threaded render loop the orbit keeps turning
// while the GUI thread is busy.  Same look and speed as OrbitLoader; under
// reduce motion it stays still.
ShaderEffect {
    id: root

    property color dotColor: Theme.primary
    property real phase: 0
    readonly property size itemSize: Qt.size(width, height)

    implicitWidth: 124
    implicitHeight: 82
    width: implicitWidth
    height: implicitHeight
    fragmentShader: Qt.resolvedUrl("../shaders/orbit.frag.qsb")

    UniformAnimator {
        target: root
        uniform: "phase"
        from: 0
        to: 2 * Math.PI
        duration: Theme.motion.loopPulse * 2
        loops: Animation.Infinite
        running: root.visible && !Theme.reduceMotion
    }
}

#version 440
// Project-loading orbit drawn in one pass so a UniformAnimator can move it on
// the render thread (see components/ShaderOrbitLoader.qml).  Same geometry as
// components/OrbitLoader.qml: 12 dots on a tilted ellipse, depth sets the dot
// size (4-10.5 px) and opacity (0.18-1).  All dots share one colour, so the
// result does not depend on drawing order.
layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;
layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    float phase;
    vec2 itemSize;
    vec4 dotColor;
};

void main() {
    const float TAU = 6.28318530718;
    const float RX = 44.0;
    const float RY = 17.0;
    const float TILT = -0.30;
    vec2 p = qt_TexCoord0 * itemSize - itemSize * 0.5;
    float aa = max(fwidth(p.x), 1e-3);
    float clear = 1.0;
    for (int i = 0; i < 12; ++i) {
        float angle = phase + float(i) * TAU / 12.0;
        float depth = (sin(angle) + 1.0) * 0.5;
        float radius = (4.0 + depth * 6.5) * 0.5;
        float ex = cos(angle) * RX;
        float ey = sin(angle) * RY;
        vec2 c = vec2(ex * cos(TILT) - ey * sin(TILT), ex * sin(TILT) + ey * cos(TILT));
        float coverage = clamp((radius - length(p - c)) / aa + 0.5, 0.0, 1.0);
        clear *= 1.0 - coverage * (0.18 + depth * 0.82);
    }
    float a = (1.0 - clear) * dotColor.a * qt_Opacity;
    fragColor = vec4(dotColor.rgb * a, a);
}

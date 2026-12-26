import JarvisCore
import simd

/// The orb's Metal shader, compiled from source when the app runs: the app is built with SwiftPM, which
/// does not turn `.metal` files into a library. A unit test compiles it on machines with a Metal device.
///
/// Translucent sphere lit by two flowing ribbons. Surface coordinates bend the filaments
/// around the glass. Mood and audio level control the waves, rim, glow and exposure.
public enum OrbShader {
    public static let vertexFunction = "orb_vertex"
    public static let fragmentFunction = "orb_fragment"

    public static let source = """
    #include <metal_stdlib>
    using namespace metal;

    struct OrbUniforms {
        float time;
        float level;
        float speed;
        float exposure;
        float glow;
        float wave;
        float ripple;
        float core;
        float2 size;
    };

    struct VertexOut {
        float4 position [[position]];
        float2 uv;
    };

    // One triangle that covers the view; uv has its origin at the top left.
    vertex VertexOut orb_vertex(uint vid [[vertex_id]]) {
        float2 corner = float2(float((vid << 1) & 2), float(vid & 2));
        VertexOut out;
        out.position = float4(corner * 2.0 - 1.0, 0.0, 1.0);
        out.uv = float2(corner.x, 1.0 - corner.y);
        return out;
    }

    static float hash31(float3 p) {
        p = fract(p * 0.3183099 + 0.1);
        p *= 17.0;
        return fract(p.x * p.y * p.z * (p.x + p.y + p.z));
    }

    static float noise3(float3 x) {
        float3 i = floor(x);
        float3 f = fract(x);
        f = f * f * (3.0 - 2.0 * f);
        float n000 = hash31(i);
        float n100 = hash31(i + float3(1, 0, 0));
        float n010 = hash31(i + float3(0, 1, 0));
        float n110 = hash31(i + float3(1, 1, 0));
        float n001 = hash31(i + float3(0, 0, 1));
        float n101 = hash31(i + float3(1, 0, 1));
        float n011 = hash31(i + float3(0, 1, 1));
        float n111 = hash31(i + float3(1, 1, 1));
        float lower = mix(mix(n000, n100, f.x), mix(n010, n110, f.x), f.y);
        float upper = mix(mix(n001, n101, f.x), mix(n011, n111, f.x), f.y);
        return mix(lower, upper, f.z);
    }

    static float layered(float3 p) {
        float value = 0.0;
        float amplitude = 0.5;
        for (int octave = 0; octave < 5; octave++) {
            value += amplitude * noise3(p);
            p = p * 2.03 + float3(1.7, 9.2, 3.1);
            amplitude *= 0.5;
        }
        return value;
    }

    fragment float4 orb_fragment(VertexOut in [[stage_in]], constant OrbUniforms &u [[buffer(0)]]) {
        float2 p = in.uv * 2.0 - 1.0;
        float pixel = 2.0 / max(1.0, min(u.size.x, u.size.y));
        float t = u.time * u.speed;

        // The disc: 84 % of the view, breathing a little; while speaking its rim ripples with the voice.
        float angle = atan2(p.y, p.x);
        float ripple = u.ripple * (0.35 + 0.65 * u.level);
        float edge = 0.84 * (1.0 + 0.006 * sin(angle * 3.0 + u.time * 0.7) + 0.018 * ripple * sin(angle * 10.0 - u.time * 7.0));
        float d = length(p);
        float r = d / edge;
        float inside = 1.0 - smoothstep(1.0 - pixel / edge, 1.0 + pixel / edge, r);

        // The glow around the disc, wider and brighter with the microphone while listening.
        float glowStrength = u.glow * (0.6 + 0.4 * u.level);
        float halo = exp(-max(0.0, d - edge) * (11.0 - 5.0 * glowStrength)) * glowStrength * 0.85;
        // It reaches nothing at the view's edge, so the view's square never shows.
        halo *= 1.0 - smoothstep(0.9, 1.0, d);
        float3 haloColor = float3(0.282, 0.471, 1.000);

        float3 color = float3(0.0);
        if (inside > 0.0) {
            float2 q2 = p / edge;
            float z = sqrt(max(0.0, 1.0 - dot(q2, q2)));
            float3 normal = normalize(float3(q2, z));

            float3 ice = float3(0.44, 0.92, 1.0);
            float3 blue = float3(0.15, 0.42, 1.0);
            float3 violet = float3(0.63, 0.36, 1.0);
            float x = q2.x;
            float y = q2.y;
            float3 drift = float3(t * 0.26, -t * 0.12, 0.15 * t);
            float haze = layered(normal * 2.0 + drift);
            float swirl = layered(normal * 2.6 + haze + drift);
            float3 ink = mix(ice, violet, smoothstep(-0.65, 0.55, x));
            float intensity = 0.8 + 0.45 * u.level;

            // Deep, translucent glass with a reflected sky and a smaller pool of violet light.
            color = float3(0.026, 0.045, 0.17) + blue * haze * 0.33;
            float2 spot = q2 - float2(-0.42, -0.61);
            color += ice * exp(-dot(spot, spot) * 5.8) * (0.42 + 0.64 * swirl);
            spot = q2 - float2(0.58, 0.42);
            color += violet * exp(-dot(spot, spot) * 6.0) * (0.44 + 0.42 * swirl);
            color += blue * (0.12 + haze) * smoothstep(0.18, 0.95, r) * 0.45;

            // A pair of luminous folds, each resolved into fine lines when there are enough pixels.
            float bend = (swirl - 0.5) * 0.18 + 0.055 * sin(t * 0.9);
            float motion = (0.12 * u.wave + 0.07 * u.level) * sin(x * 5.5 - u.time * 3.5);
            float surface = x * (1.0 + 0.36 * (1.0 - z));
            float a = y - bend - motion - 0.29 * sin(3.2 * surface - 0.25 + 0.53 * sin(t));
            float b = y + bend + motion + 0.23 * sin(4.3 * surface + 0.8 * cos(t)) - 0.09;
            float spread = 0.12 + 0.19 * (0.5 + 0.5 * cos(4.8 * x + t));
            float filament = abs(a / spread);
            float detail = smoothstep(90.0, 340.0, u.size.x);
            float threads = pow(0.5 + 0.5 * cos(filament * 42.0), 4.0);
            float light = exp(-filament * 1.7) * (0.68 + detail * threads * 0.5);
            light += exp(-abs(a) * 60.0) * 0.7;
            light += exp(-abs(b) * 10.0) * (0.45 + 0.24 * cos(b * 114.0) * detail);
            color += ink * light * intensity * (0.5 + 0.6 * z);
            color += blue * exp(-abs(a) * 2.6) * (0.38 + 0.6 * haze);
            color += ice * exp(-abs(b) * 120.0) * 0.54;
            color += exp(-dot(q2, q2) * 3.0) * u.core * 0.64 * ice;

            // Fresnel reflection and two fine highlights along the curved edge.
            float edgeLight = 0.45 + 0.55 * abs(sin(angle + 0.65 + 0.22 * sin(t)));
            color += ink * edgeLight * (0.42 * pow(r, 7.0) + 1.22 * pow(r, 75.0));
            color += ice * exp(-abs(r - 0.938) * 115.0) * max(0.0, -y) * 0.42;
            color *= u.exposure;
            color += (hash31(float3(in.uv * u.size, floor(u.time * 16.0))) - 0.5) * 0.023;
            color = saturate(color);
        }
        float alpha = inside + halo * (1.0 - inside);
        return float4(color * inside + haloColor * halo * (1.0 - inside), alpha);
    }
    """

    /// The uniforms, laid out as the shader's `OrbUniforms`.
    public struct Uniforms: Equatable, Sendable {
        public var time: Float = 0
        public var level: Float = 0
        public var speed: Float
        public var exposure: Float
        public var glow: Float
        public var wave: Float
        public var ripple: Float
        public var core: Float
        public var size: SIMD2<Float> = .zero
    }

    /// How each mood moves and lights the orb.
    public static func style(_ mood: OrbMood) -> Uniforms {
        switch mood {
        case .standby: Uniforms(speed: 0.25, exposure: 0.94, glow: 0.48, wave: 0, ripple: 0, core: 0)
        case .listening: Uniforms(speed: 0.45, exposure: 1.1, glow: 1.0, wave: 0, ripple: 0, core: 0.15)
        case .working: Uniforms(speed: 1.1, exposure: 0.95, glow: 0.45, wave: 1, ripple: 0, core: 0)
        case .speaking: Uniforms(speed: 0.6, exposure: 1.0, glow: 0.55, wave: 0, ripple: 1, core: 0.1)
        case .asking: Uniforms(speed: 0.15, exposure: 1.0, glow: 0.5, wave: 0, ripple: 0, core: 1)
        }
    }

    /// One frame's step from the current style towards the mood's, so a change of mood flows.
    public static func approach(_ current: Uniforms, _ target: Uniforms, rate: Float) -> Uniforms {
        var next = current
        next.speed += (target.speed - current.speed) * rate
        next.exposure += (target.exposure - current.exposure) * rate
        next.glow += (target.glow - current.glow) * rate
        next.wave += (target.wave - current.wave) * rate
        next.ripple += (target.ripple - current.ripple) * rate
        next.core += (target.core - current.core) * rate
        return next
    }
}

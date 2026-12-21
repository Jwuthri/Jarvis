import JarvisCore
import simd

/// The orb's Metal shader, compiled from source when the app runs: the app is built with SwiftPM, which
/// does not turn `.metal` files into a library. A unit test compiles it on machines with a Metal device.
///
/// The orb is a sphere whose disc fills 84 % of the view, with a soft glow around it. A strong soft light
/// comes from the top left and a dark rim closes the lower right. One bright cloud band drifts through
/// the middle with finer wisps around it, and a fine grain sits over it all. The moods differ in one
/// still frame: standby is calm and darker; listening is brighter with a wider glow that follows the
/// microphone; working sends a wave through the band; speaking makes the rim ripple with the voice;
/// asking holds still with a larger bright core.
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

            float3 top = float3(0.424, 0.596, 1.000);
            float3 deep = float3(0.157, 0.322, 0.961);
            float3 shadow = float3(0.055, 0.090, 0.416);
            float3 abyss = float3(0.016, 0.027, 0.165);
            float3 highlight = float3(0.494, 0.788, 1.000);
            float3 mist = float3(0.847, 0.933, 1.000);
            float y = (q2.y + 1.0) * 0.5;
            color = mix(mix(top, deep, saturate(y / 0.5)), mix(deep, shadow, saturate((y - 0.5) / 0.5)), step(0.5, y));

            // One bright band through the middle, tilted, bent by noise, and by a wave while working.
            float3 drift = float3(t * 0.35, -t * 0.20, t * 0.15);
            float tilt = 0.35;
            float across = q2.y * cos(tilt) - q2.x * sin(tilt);
            float centre = 0.06 * sin(t * 0.8) - 0.04
                + u.wave * 0.17 * sin(q2.x * 5.5 - u.time * 3.5)
                + 0.12 * (layered(normal * 1.3 + drift) - 0.5);
            float band = exp(-pow((across - centre) / 0.19, 2.0));
            float3 q = normal * 1.7 + drift;
            float warp = layered(q + float3(0.0, 0.0, t * 0.3));
            float wisps = smoothstep(0.5, 0.86, layered(q * 1.5 + warp * 1.8)) * (0.35 + 0.65 * band);
            color = mix(color, mix(highlight, mist, wisps * 0.6), saturate(band * 0.8 + wisps * 0.35));

            // A strong soft light from the top left, and the shading it gives.
            float3 light = normalize(float3(-0.55, -0.65, 0.55));
            float diffuse = saturate(dot(normal, light));
            color *= (0.35 + 0.8 * diffuse) * mix(0.7, 1.0, z);
            float2 spot = q2 - float2(-0.36, -0.42);
            color += exp(-dot(spot, spot) * 5.5) * 0.55 * mist;

            // While asking, a larger bright core.
            color += exp(-dot(q2, q2) * 2.6) * u.core * 0.55 * mist;

            // The dark lower-right rim.
            float rim = smoothstep(0.45, 1.0, r) * smoothstep(-0.3, 0.9, dot(q2, normalize(float2(0.6, 0.8))));
            color = mix(color, abyss, rim * 0.92);

            // The upper rim catches the glow.
            float fresnel = pow(1.0 - z, 3.0) * (1.0 - rim);
            color += fresnel * glowStrength * highlight * 0.6;

            // Keep the blue rich after the shading.
            float luma = dot(color, float3(0.2126, 0.7152, 0.0722));
            color = max(float3(0.0), mix(float3(luma), color, 1.3));
            color *= u.exposure;
            color += (hash31(float3(in.uv * u.size, floor(u.time * 24.0))) - 0.5) * 0.035;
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
        case .standby: Uniforms(speed: 0.25, exposure: 0.78, glow: 0.25, wave: 0, ripple: 0, core: 0)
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

import JarvisCore
import simd

/// The orb's Metal shader, compiled from source when the app runs: the app is built with SwiftPM, which
/// does not turn `.metal` files into a library. A unit test compiles it on machines with a Metal device.
///
/// The orb is a sphere lit from the top left. Inside it a cloud of layered noise drifts across the
/// surface; a dark rim closes the lower edge, the upper rim glows with the microphone level while Jarvis
/// listens, rings run outwards with the voice while it speaks, and a fine grain sits over it all.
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
        float glow;
        float ripple;
        float pulse;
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

        // The outline breathes a little, and shivers with the voice.
        float angle = atan2(p.y, p.x);
        float edge = 0.96
            + 0.010 * sin(angle * 3.0 + u.time * 0.7)
            + 0.007 * sin(angle * 5.0 - u.time * 0.9)
            + 0.018 * u.ripple * u.level * sin(angle * 6.0 + u.time * 6.0);
        float r = length(p) / edge;
        float alpha = 1.0 - smoothstep(1.0 - pixel, 1.0 + pixel, r);
        if (alpha <= 0.0) {
            return float4(0.0);
        }
        float2 q2 = p / edge;
        float z = sqrt(max(0.0, 1.0 - dot(q2, q2)));
        float3 normal = normalize(float3(q2, z));

        // The cloud: a large soft mass of slow noise, brightest towards the top, with finer wisps
        // warped through it, all drifting over the surface with time.
        float t = u.time * u.speed;
        float3 drift = float3(t * 0.35, -t * 0.20, t * 0.15);
        float mass = layered(normal * 0.9 + drift * 0.6);
        mass = smoothstep(0.40, 0.62, mass) * smoothstep(0.95, -0.35, p.y);
        float3 q = normal * 1.6 + drift;
        float warp = layered(q + float3(0.0, 0.0, t * 0.3));
        float wisps = layered(q * 1.4 + warp * 1.8);
        wisps += 0.22 * u.ripple * u.level * sin(r * 14.0 - u.time * 7.0) * (1.0 - r);
        wisps = smoothstep(0.52, 0.88, wisps);

        float3 top = float3(0.424, 0.596, 1.000);
        float3 deep = float3(0.157, 0.322, 0.961);
        float3 shadow = float3(0.055, 0.090, 0.416);
        float3 abyss = float3(0.016, 0.027, 0.165);
        float3 highlight = float3(0.494, 0.788, 1.000);
        float3 mist = float3(0.847, 0.933, 1.000);
        float y = (p.y + 1.0) * 0.5;
        float3 base = mix(mix(top, deep, saturate(y / 0.5)), mix(deep, shadow, saturate((y - 0.5) / 0.5)), step(0.5, y));
        float3 cloudColor = mix(highlight, mist, wisps);
        float3 color = mix(base, cloudColor, saturate(mass * 0.9 + wisps * 0.45));
        // A soft violet lobe on the right, under the cloud.
        float lobe = exp(-dot(p - float2(0.42, -0.05), p - float2(0.42, -0.05)) * 6.0);
        color = mix(color, float3(0.541, 0.667, 1.000), lobe * 0.35);

        // Light from the top left, its shine, and a darker limb.
        float3 light = normalize(float3(-0.55, -0.65, 0.55));
        float diffuse = saturate(dot(normal, light));
        color *= (0.38 + 0.78 * diffuse) * mix(0.72, 1.0, z);
        float shine = pow(saturate(dot(reflect(-light, normal), float3(0.0, 0.0, 1.0))), 20.0);
        color += shine * 0.4 * mist;

        // The dark lower rim.
        float rim = smoothstep(0.4, 1.0, r) * smoothstep(-0.1, 0.8, p.y);
        color = mix(color, abyss, rim * 0.9);

        // The upper rim glows with the microphone level while listening, and pulses while asking.
        float fresnel = pow(1.0 - z, 3.0) * (1.0 - rim);
        float lit = u.glow * (0.35 + 0.65 * u.level) + u.pulse * (0.5 + 0.5 * sin(u.time * 3.0));
        color += fresnel * lit * highlight * 0.7;

        // Fine grain.
        color += (hash31(float3(in.uv * u.size, floor(u.time * 24.0))) - 0.5) * 0.035;
        color = saturate(color);
        return float4(color * alpha, alpha);
    }
    """

    /// The uniforms, laid out as the shader's `OrbUniforms`.
    public struct Uniforms: Equatable, Sendable {
        public var time: Float = 0
        public var level: Float = 0
        public var speed: Float
        public var glow: Float
        public var ripple: Float
        public var pulse: Float
        public var size: SIMD2<Float> = .zero
    }

    /// How fast the cloud drifts and what lights up, per mood.
    public static func style(_ mood: OrbMood) -> Uniforms {
        switch mood {
        case .standby: Uniforms(speed: 0.25, glow: 0.15, ripple: 0, pulse: 0)
        case .listening: Uniforms(speed: 0.45, glow: 1.0, ripple: 0, pulse: 0)
        case .working: Uniforms(speed: 1.2, glow: 0.3, ripple: 0, pulse: 0)
        case .speaking: Uniforms(speed: 0.6, glow: 0.4, ripple: 1.0, pulse: 0)
        case .asking: Uniforms(speed: 0.4, glow: 0.3, ripple: 0, pulse: 0.6)
        }
    }

    /// One frame's step from the current style towards the mood's, so a change of mood flows.
    public static func approach(_ current: Uniforms, _ target: Uniforms, rate: Float) -> Uniforms {
        var next = current
        next.speed += (target.speed - current.speed) * rate
        next.glow += (target.glow - current.glow) * rate
        next.ripple += (target.ripple - current.ripple) * rate
        next.pulse += (target.pulse - current.pulse) * rate
        return next
    }
}

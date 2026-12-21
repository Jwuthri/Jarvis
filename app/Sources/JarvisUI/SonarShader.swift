import simd

/// The sonar's Metal shader, compiled from source when the app runs, like the orb's. A unit test compiles
/// it on machines with a Metal device.
///
/// A round scope on a near-black disc: range rings, faint bearing spokes, brighter cardinal lines, a ring
/// of ticks around the edge (long every 30 degrees, short every 6) and a small hub. In sweep mode a beam
/// turns with a bright leading edge, an afterglow that fades over a third of a turn, a soft fill under the
/// trail and a bloom; each contact flashes when the beam passes it and throws a short ring, then fades
/// until the next pass. In pulse mode rings rise from the centre. The window a job works in is a dashed
/// frame. Fine grain over it all; one accent colour.
public enum SonarShader {
    public static let vertexFunction = "sonar_vertex"
    public static let fragmentFunction = "sonar_fragment"
    /// The most contacts the shader draws.
    public static let maxContacts = 12

    public static let source = """
    #include <metal_stdlib>
    using namespace metal;

    struct SonarUniforms {
        float time;
        float mode;          // 0 idle, 1 sweep, 2 pulse
        float contactCount;
        float hasFrame;
        float4 frame;        // the target window in dial units: min x, min y, max x, max y (y down)
        float2 size;
        float2 padding;
    };

    struct VertexOut {
        float4 position [[position]];
        float2 uv;
    };

    vertex VertexOut sonar_vertex(uint vid [[vertex_id]]) {
        float2 corner = float2(float((vid << 1) & 2), float(vid & 2));
        VertexOut out;
        out.position = float4(corner * 2.0 - 1.0, 0.0, 1.0);
        out.uv = float2(corner.x, 1.0 - corner.y);
        return out;
    }

    static float hash21(float2 p) {
        p = fract(p * float2(123.34, 456.21));
        p += dot(p, p + 45.32);
        return fract(p.x * p.y);
    }

    // How far behind the beam a bearing lies, 0...2pi (0: on the beam).
    static float behind(float beam, float bearing) {
        float d = beam - bearing;
        return d - 6.2831853 * floor(d / 6.2831853);
    }

    static float line(float distance, float width, float pixel) {
        return 1.0 - smoothstep(width * 0.5, width * 0.5 + pixel, distance);
    }

    fragment float4 sonar_fragment(VertexOut in [[stage_in]], constant SonarUniforms &u [[buffer(0)]],
                                   constant float4 *contacts [[buffer(1)]]) {
        float2 p = in.uv * 2.0 - 1.0;
        float pixel = 2.0 / max(1.0, min(u.size.x, u.size.y));
        float r = length(p);
        float disc = 1.0 - smoothstep(0.985 - pixel, 0.985 + pixel, r);
        if (disc <= 0.0) {
            return float4(0.0);
        }
        // Bearing: 0 at the top, growing clockwise.
        float bearing = atan2(p.x, -p.y);
        if (bearing < 0.0) { bearing += 6.2831853; }

        float3 accent = float3(0.561, 0.706, 1.000);
        float3 hot = float3(0.847, 0.933, 1.000);
        float3 color = mix(float3(0.035, 0.040, 0.060), float3(0.016, 0.018, 0.027), smoothstep(0.0, 1.0, r));
        float light = 0.0;

        // Range rings, bearing spokes, cardinal lines, the hub.
        float ring = abs(fract(r * 6.0 + 0.5) - 0.5) / 6.0;
        light += line(ring, pixel * 0.9, pixel) * 0.16 * step(r, 0.9);
        float spoke = abs(fract(bearing / 6.2831853 * 12.0 + 0.5) - 0.5) * 6.2831853 / 12.0 * r;
        light += line(spoke, pixel * 0.8, pixel) * 0.07 * step(0.04, r) * step(r, 0.9);
        float cardinal = min(abs(p.x), abs(p.y));
        light += line(cardinal, pixel * 0.9, pixel) * 0.12 * step(r, 0.9);
        light += (1.0 - smoothstep(0.022, 0.022 + pixel, r)) * 0.8;
        light += line(abs(r - 0.045), pixel, pixel) * 0.35;

        // Ticks around the edge: long every 30 degrees, short every 6, and the rim.
        float tick6 = abs(fract(bearing / 6.2831853 * 60.0 + 0.5) - 0.5) * 6.2831853 / 60.0 * r;
        float tick30 = abs(fract(bearing / 6.2831853 * 12.0 + 0.5) - 0.5) * 6.2831853 / 12.0 * r;
        float shortBand = step(0.925, r) * step(r, 0.965);
        float longBand = step(0.885, r) * step(r, 0.965);
        light += line(tick6, pixel * 0.9, pixel) * shortBand * 0.32;
        light += line(tick30, pixel * 1.6, pixel) * longBand * 0.6;
        light += line(abs(r - 0.97), pixel * 1.2, pixel) * 0.45;

        float beam = u.time * 1.5707963;   // a quarter turn a second
        if (u.mode > 0.5 && u.mode < 1.5) {
            float lag = behind(beam, bearing);
            float edge = exp(-lag * r * 60.0) * step(r, 0.965);
            float trail = exp(-lag * 3.2) * step(lag, 2.0944) * step(r, 0.965);
            light += edge * 1.1 + trail * 0.42;
            color += accent * trail * 0.10 * (0.4 + 0.6 * r);
            color += accent * exp(-lag * 14.0) * 0.08;   // bloom along the beam
        } else if (u.mode > 1.5) {
            for (int k = 0; k < 3; k++) {
                float radius = fract(u.time * 0.32 + float(k) / 3.0) * 0.96;
                float fade = 1.0 - radius / 0.96;
                light += line(abs(r - radius), pixel * 1.6, pixel) * fade * 0.85;
                color += accent * exp(-abs(r - radius) * 28.0) * fade * 0.10;
            }
        }

        // The target window, as a dashed frame.
        if (u.hasFrame > 0.5) {
            float2 lo = u.frame.xy;
            float2 hi = u.frame.zw;
            float2 inside = clamp(p, lo, hi);
            float outside = length(p - inside);
            float border = outside > 0.0 ? outside : min(min(p.x - lo.x, hi.x - p.x), min(p.y - lo.y, hi.y - p.y));
            float dash = step(0.5, fract((p.x + p.y) * 22.0));
            light += line(border, pixel * 1.2, pixel) * dash * 0.45;
        }

        // Contacts: a bright core, a glow, a flash and a ring when the beam passes.
        int count = int(u.contactCount);
        for (int i = 0; i < count; i++) {
            float4 contact = contacts[i];
            float2 at = contact.xy;
            float strength = contact.z;
            float d = length(p - at);
            float since = 3.0;
            if (u.mode > 0.5 && u.mode < 1.5) {
                float contactBearing = atan2(at.x, -at.y);
                if (contactBearing < 0.0) { contactBearing += 6.2831853; }
                since = behind(beam, contactBearing) / 1.5707963;   // seconds since the beam passed
            }
            float flash = u.mode > 0.5 && u.mode < 1.5 ? exp(-since * 1.4) : 1.0;
            float lit = strength * (0.55 + 0.45 * flash);
            color += hot * exp(-d * d * 2600.0) * lit * 1.4;     // the blip's white-hot core
            light += exp(-d * d * 600.0) * lit * 0.55;          // its glow
            light += exp(-d * d * 90.0) * lit * flash * 0.12;   // a wide bloom just after the beam passes
            float ringRadius = since * 0.09;
            light += line(abs(d - ringRadius), pixel * 1.4, pixel) * exp(-since * 2.2) * strength * step(since, 1.2) * 0.9;
        }

        color += accent * light;
        color += (hash21(in.uv * u.size + floor(u.time * 24.0)) - 0.5) * 0.03;
        color = saturate(color);
        return float4(color * disc, disc);
    }
    """

    /// The uniforms, laid out as the shader's `SonarUniforms`.
    public struct Uniforms: Equatable, Sendable {
        public var time: Float = 0
        public var mode: Float = 0
        public var contactCount: Float = 0
        public var hasFrame: Float = 0
        public var frame: SIMD4<Float> = .zero
        public var size: SIMD2<Float> = .zero
        public var padding: SIMD2<Float> = .zero
    }
}

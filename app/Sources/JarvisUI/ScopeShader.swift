import simd

/// The scope's Metal shader, compiled from source when the app runs, like the orb's. A unit test compiles
/// it on machines with a Metal device.
///
/// The radar of the design board: a dark disc with three range rings, two cross lines and a rim; a sweep
/// that turns once in four seconds, its trail fading over 74 degrees behind a bright leading edge with a
/// fine speckle in it; ticks around the edge; Jarvis's pointer as a bright contact with a soft halo and
/// glow, and the place it acted before as a faint one. One accent colour.
public enum ScopeShader {
    public static let vertexFunction = "scope_vertex"
    public static let fragmentFunction = "scope_fragment"
    /// Seconds for one turn of the sweep.
    public static let turn: Float = 4

    public static let source = """
    #include <metal_stdlib>
    using namespace metal;

    struct ScopeUniforms {
        float time;
        float hasContact;
        float hasPrevious;
        float points;        // the view's side in points
        float4 contacts;     // the pointer (x, y) and the place before (z, w), dial units, y down
        float2 size;         // the drawable in pixels
        float2 padding;
    };

    struct VertexOut {
        float4 position [[position]];
        float2 uv;
    };

    vertex VertexOut scope_vertex(uint vid [[vertex_id]]) {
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

    // A line of `width` around distance 0, smoothed over one pixel.
    static float line(float distance, float width, float pixel) {
        return 1.0 - smoothstep(width * 0.5, width * 0.5 + pixel, distance);
    }

    fragment float4 scope_fragment(VertexOut in [[stage_in]], constant ScopeUniforms &u [[buffer(0)]]) {
        float2 p = in.uv * 2.0 - 1.0;                 // y down, like the dial units
        float pixel = 2.0 / max(1.0, min(u.size.x, u.size.y));
        float pt = 2.0 / max(1.0, u.points);          // one point in dial units
        float r = length(p);
        float disc = 1.0 - smoothstep(1.0 - pixel, 1.0, r);
        if (disc <= 0.0) {
            return float4(0.0);
        }
        float3 accent = float3(0.561, 0.706, 1.000);
        float3 hot = float3(0.847, 0.933, 1.000);
        float3 color = float3(0.055, 0.059, 0.078);   // #0E0F14

        // Three range rings every 22 points, the cross lines and the rim.
        float lines = 0.0;
        for (int k = 1; k <= 3; k++) {
            lines = max(lines, line(abs(r - (22.0 * float(k) - 0.5) * pt), pt, pixel));
        }
        lines = max(lines, line(abs(p.x), pt, pixel));
        lines = max(lines, line(abs(p.y), pt, pixel));
        color = mix(color, accent, lines * 0.22);
        color = mix(color, accent, line(abs(r - (1.0 - 0.5 * pt)), pt, pixel) * 0.35);

        // Ticks around the edge: every 6 degrees, longer every 30.
        float bearing = atan2(p.x, -p.y);             // 0 at the top, clockwise
        if (bearing < 0.0) { bearing += 6.2831853; }
        float tick6 = abs(fract(bearing / 6.2831853 * 60.0 + 0.5) - 0.5) * 6.2831853 / 60.0 * r;
        float tick30 = abs(fract(bearing / 6.2831853 * 12.0 + 0.5) - 0.5) * 6.2831853 / 12.0 * r;
        float shortBand = step(1.0 - 5.0 * pt, r) * step(r, 1.0 - 1.5 * pt);
        float longBand = step(1.0 - 8.0 * pt, r) * step(r, 1.0 - 1.5 * pt);
        color = mix(color, accent, max(line(tick6, pt, pixel) * shortBand * 0.3, line(tick30, pt, pixel) * longBand * 0.5));

        // The sweep: the trail rises from nothing 74 degrees back to half strength at the beam.
        float beam = fract(u.time / \(turn)) * 6.2831853;
        float lag = beam - bearing;
        lag -= 6.2831853 * floor(lag / 6.2831853);
        float span = 74.0 / 360.0 * 6.2831853;
        float trail = lag < span ? 0.5 * (1.0 - lag / span) : 0.0;
        float speckle = hash21(floor(in.uv * u.size * 0.5) + floor(u.time * 12.0));
        trail *= 0.75 + 0.5 * speckle;
        color = mix(color, accent, trail);
        float edge = line(lag * r, 1.2 * pt, pixel) + line((6.2831853 - lag) * r, 1.2 * pt, pixel);
        color = mix(color, hot, min(1.0, edge) * 0.85 * step(r, 1.0 - pt));

        // The place before: a faint dot of 5 points.
        if (u.hasPrevious > 0.5) {
            float d = length(p - u.contacts.zw);
            color = mix(color, accent, (1.0 - smoothstep(2.5 * pt - pixel, 2.5 * pt, d)) * 0.7);
        }
        // The pointer: a glow, a soft halo of 5 points around a bright dot of 8.
        if (u.hasContact > 0.5) {
            float d = length(p - u.contacts.xy);
            float glow = exp(-pow(max(0.0, d - 7.0 * pt) / (7.0 * pt), 2.0)) * 0.7;
            color = mix(color, accent, glow);
            color = mix(color, accent, (1.0 - smoothstep(9.0 * pt - pixel, 9.0 * pt, d)) * 0.25);
            color = mix(color, hot, 1.0 - smoothstep(4.0 * pt - pixel, 4.0 * pt, d));
        }
        return float4(color * disc, disc);
    }
    """

    /// The shader's bytes, laid out as `ScopeUniforms`.
    public struct Uniforms: Equatable, Sendable {
        public var time: Float = 0
        public var hasContact: Float = 0
        public var hasPrevious: Float = 0
        public var points: Float = 0
        public var contacts: SIMD4<Float> = .zero
        public var size: SIMD2<Float> = .zero
        public var padding: SIMD2<Float> = .zero
    }
}

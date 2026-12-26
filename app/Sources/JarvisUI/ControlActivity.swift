import JarvisCore
import SwiftUI

/// Display the latest view independently of the "before" image attached to each input.
/// Only job frames from the existing client stream are used. Opening this never starts capture.
struct ControlActivity: View {
    let reading: ScopeReading
    let model: SessionModel
    let job: JobView
    let now: Double
    @State private var selected: OpenStep?
    @State private var expanded = false
    @State private var showAll = false

    private var running: Bool { reading.phase == .working }
    private var steps: [ScopeStep] {
        Array(reading.steps.suffix(showAll ? ScopeReading.stepLimit : 4).reversed())
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 8) {
                Circle().fill(running ? Palette.accent : Palette.secondary).frame(width: 7, height: 7)
                Text(job.dryRun ? "Dry run" : reading.title).font(Typeface.smallStrong).lineLimit(2)
                Spacer(minLength: 0)
                Text(TimeText.elapsed(job.elapsed(now: now))).monospacedDigit()
                    .font(Typeface.small).foregroundStyle(Palette.secondary)
            }
            if let frame = reading.frames.last {
                Button { expanded = true } label: {
                    preview(frame, maxPixel: 720)
                        .frame(maxWidth: .infinity, maxHeight: 215)
                        .background(Color.black.opacity(0.45))
                        .clipShape(RoundedRectangle(cornerRadius: Radius.insetCard))
                        .overlay(alignment: .bottomTrailing) {
                            Image(systemName: "arrow.up.left.and.arrow.down.right")
                                .font(.system(size: 11, weight: .medium)).foregroundStyle(.white)
                                .padding(7).background(Color.black.opacity(0.7), in: Circle()).padding(7)
                        }
                }
                .buttonStyle(.plain).help("Expand the latest view")
                .accessibilityLabel("Expand the latest view")
            } else if running {
                Text(job.notes.last ?? "Waiting for the first view…")
                    .font(Typeface.body).foregroundStyle(Palette.secondary)
            }
            if job.state == .running {
                HStack {
                    stopButton
                    Spacer()
                    Text(job.approvalText ?? job.accessText).font(Typeface.small)
                        .foregroundStyle(Palette.secondary).multilineTextAlignment(.trailing)
                }
            }
            if !steps.isEmpty {
                Hairline()
                Text("Actions").sectionLabel()
                ForEach(steps, id: \.number) { step in
                    Button { selected = OpenStep(number: step.number) } label: {
                        row(step).contentShape(Rectangle())
                    }
                    .buttonStyle(.plain).help("Review step \(step.number)")
                }
                if reading.steps.count > 4 {
                    Button(showAll ? "Show recent actions" : "Show all \(reading.steps.count) actions") { showAll.toggle() }
                        .buttonStyle(.plain).foregroundStyle(Palette.accent).font(Typeface.smallStrong)
                }
            }
        }
        .padding(14).card(radius: Radius.insetCard)
        .sheet(item: $selected) { item in
            VStack {
                StepPicture(reading: reading, number: item.number)
                if job.state == .running { stopButton.padding(.bottom, 14) }
            }
        }
        .sheet(isPresented: $expanded) {
            VStack(spacing: 16) {
                HStack {
                    Text(reading.title).font(Typeface.cardTitle)
                    Spacer()
                    if job.state == .running { stopButton }
                    Button("Close") { expanded = false }.keyboardShortcut(.cancelAction)
                }
                if let frame = reading.frames.last {
                    preview(frame, maxPixel: ScopeColors.lensPixels)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
                Text(reading.line).font(Typeface.body)
            }
            .padding(20).frame(width: 900, height: 610)
            .background(Palette.background).foregroundStyle(Palette.text)
        }
    }

    private var stopButton: some View {
        Button { model.stopJob() } label: {
            Label(job.stopping ? "Stopping…" : "Stop job", systemImage: "stop.fill")
        }
        .buttonStyle(JarvisButtonStyle(.secondary, height: 30, compact: true))
        .disabled(job.stopping || !model.connected)
    }

    @ViewBuilder private func preview(_ frame: JobFrame, maxPixel: Int) -> some View {
        if let image = FrameImages.image(frame, maxPixel: maxPixel) {
            Image(decorative: image, scale: 1).resizable().scaledToFit()
                .overlay {
                    if let step = reading.steps.last, step.frame == frame.step,
                       frame.area.w > 0, frame.area.h > 0 {
                        GeometryReader { geo in
                            Circle().stroke(ScopeColors.outcome(step.outcome), lineWidth: 2.5)
                                .frame(width: maxPixel > 720 ? 32 : 16, height: maxPixel > 720 ? 32 : 16)
                                .background(.black.opacity(0.22), in: Circle())
                                .shadow(color: .black, radius: 2)
                                .position(x: (step.x - frame.area.x) / frame.area.w * geo.size.width,
                                          y: (step.y - frame.area.y) / frame.area.h * geo.size.height)
                        }.clipped()
                    }
                }
        } else {
            Text("Preview unavailable").font(Typeface.body).foregroundStyle(Palette.secondary)
        }
    }

    private func row(_ step: ScopeStep) -> some View {
        let color = ScopeColors.outcome(step.outcome)
        let status = switch step.outcome {
        case "done": job.dryRun ? "Simulated" : "Input sent"
        case "refused": "Blocked"
        case "failed": "Failed"
        default: running ? "In progress" : "Interrupted"
        }
        return HStack(spacing: 11) {
            Text("\(step.number)").monospacedDigit().font(Typeface.smallStrong)
                .foregroundStyle(color).frame(width: 26, height: 26)
                .background(color.opacity(0.12), in: Circle())
            VStack(alignment: .leading, spacing: 3) {
                Text(step.title).lineLimit(2).font(Typeface.smallStrong)
                Text(status).font(Typeface.small).foregroundStyle(color)
            }
            Spacer(minLength: 0)
            Image(systemName: "chevron.right").font(.caption).foregroundStyle(Palette.secondary)
        }
    }
}

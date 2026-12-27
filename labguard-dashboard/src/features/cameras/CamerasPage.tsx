import { PageHeader, Panel, PanelTitle } from "../../components/ui";

export function CamerasPage() {
  return <div className="mx-auto max-w-6xl p-4 md:p-6">
    <PageHeader
      eyebrow="DEPRECATED FEATURE"
      title="Lab camera monitoring"
      description="Camera stream sampling and object detection have been retired."
    />
    <Panel>
      <PanelTitle>Camera monitoring is inactive</PanelTitle>
      <p className="mt-3 text-sm text-[var(--color-muted)]">
        LabGuard no longer samples camera streams or creates detections. Existing camera configuration and detection history are preserved for now. Stored evidence images continue to expire after 24 hours, and detection history continues to follow its configured retention period.
      </p>
    </Panel>
  </div>;
}

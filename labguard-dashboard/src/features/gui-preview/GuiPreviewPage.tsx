import { PageHeader } from "../../components/ui";
import { GuiCacheManager } from "./GuiCacheManager";
import { GuiInteractionInbox } from "./GuiInteractionInbox";

export function GuiPreviewPage() {
  return (
    <>
      <PageHeader
        eyebrow="TOOLS"
        title="GUI Interactions"
        description="Review installer interaction requests from devices and manage the shared interaction cache."
      />
      <GuiInteractionInbox />
      <GuiCacheManager />
    </>
  );
}

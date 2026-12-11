// Card layout (webapi/card_layout_api.py, card_layout.py): which sections the
// application card in Discord (and /lookup) shows, in which order and with
// which options, with a live preview of a real application.
import { LayoutEditor } from "../components/LayoutEditor";

export default function CardLayoutPage() {
  return (
    <LayoutEditor
      endpoint="/api/applications/card-layout"
      back={{ to: "/applications", label: "Applications" }}
      title="Card layout"
      description="What the application card in Discord shows and in which order. The portrait and name are always at the top and the buttons at the bottom. /lookup uses the same layout, without what belongs to an application."
      previewLabel="Application to preview"
      emptyText="The preview shows a real application; there isn't one with Blizzard data yet."
      savedText="Saved. New cards use it; posted cards change when they're next edited."
      lengthNote="The gear list gets what the rest leaves."
      onlyBadge="Applications only"
    />
  );
}

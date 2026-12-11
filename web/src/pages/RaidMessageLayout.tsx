// Raid message layout (webapi/raid_layout_api.py, raid_night_card.py): which
// sections a raid night's message in the raid-log channel shows, in which
// order and with which options, with a live preview of a real raid night.
import { LayoutEditor } from "../components/LayoutEditor";

export default function RaidMessageLayoutPage() {
  return (
    <LayoutEditor
      endpoint="/api/raids/message-layout"
      back={{ to: "/raids", label: "Raid nights" }}
      title="Raid message layout"
      description="What each raid night's message in the raid-log channel shows and in which order. The name, date and start time are always at the top and the buttons at the bottom. Players appear once the fights in the log start."
      previewLabel="Raid night to preview"
      emptyText="The preview shows a real raid night; there isn't one yet."
      savedText="Saved. The messages of recent raid nights are being redrawn."
      lengthNote="Long player lists are cut to fit."
    />
  );
}

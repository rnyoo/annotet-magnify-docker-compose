# A2UI in Beam chat: frontend handoff

Beam's chat can now show UI that the lens agents draw: forms, buttons, toggles, cards, KPI tiles, tables and more (A2UI v1.0). It is already on: lens-studio asks every lens for UI from our catalog. Render the `a2ui` frames with `@a2ui/react`, and send a button press back as `a2ui_messages`. Use only the open-source A2UI packages (Apache-2.0, by Google); do not add any `@copilotkit/*` package.

## How it works

1. The browser sends its chat request to lens-studio (`POST /api/v1/chat`). lens-studio adds `a2ui_capabilities` for our catalog unless the request carries its own.
2. lens-studio forwards the request to the lens. Any agent may answer with UI: the Orchestrator, Data Retrieval, an analyst, Utility or the Document Agent.
3. The stream carries the usual `thought` and `content` frames plus `{"type": "a2ui", …}` frames. Render each `a2ui` frame in the chat message for that turn.
4. When the user presses a button or submits a form on a surface, send a new chat request in the same conversation. It carries the action in `a2ui_messages`. The lens sends the action to the agent that drew that surface, and that agent answers, often with new UI.
5. Every answer comes with a surface. When no agent drew one (or its UI was rejected), the lens draws the answer itself, just before the `end` frame, as surface `answer-<id>`: its first heading as a `Heading`, each table as a `DataTable`, and the rest in `Markdown`.
6. Until the frontend renders `a2ui` frames, an answer that came with UI shows only its short text reply: the table or tiles are in the UI. Render the frames first.

## Request: two new optional fields on `POST /api/v1/chat`

| Field | Type | When to send | Value |
| --- | --- | --- | --- |
| `a2ui_capabilities` | object | Optional: lens-studio sends our catalog when it is absent; send it only to ask for other catalogs | `{"1.0": {"supportedCatalogIds": ["https://annotet.com/a2ui/catalogs/magnify/v1/catalog.json"]}}` |
| `a2ui_messages` | array | Only when the user acts on a surface | `[{"version": "1.0", "action": {…}}]` (see "Button presses and forms") |
| `query` | string | Always; required, not empty | For an action: the action's `userMessage`, else the button's label |

```json
{
  "lens_id": "<lens>",
  "assistant_id": "<assistant>",
  "conversation_id": "<conversation>",
  "query": "Show the open orders for Globex Corp"
}
```

That is a normal chat request: lens-studio adds `a2ui_capabilities` for our catalog itself. lens-studio rejects unknown fields (`extra="forbid"`); the two A2UI fields are declared and forwarded to the lens.

**Where in Beam's frontend:** the request body is built in `beam/apps/frontend/src/api/chat.js` (the `JSON.stringify({ query, …, lens_id, …, resume })` block in the function that posts the chat query). Add `a2ui_messages` there when the request is a button press. `a2ui_capabilities` is not needed: lens-studio adds it.

## Response: the `a2ui` frame

The SSE stream gains one frame type:

```
data: {"type": "a2ui", "agent": "Data Retrieval Agent", "messages": [ …A2UI v1.0 messages… ]}
```

- `messages`: A2UI v1.0 agent-to-renderer messages. Pass them to the A2UI message processor in order: `processor.processMessages(frame.messages)`.
  - `createSurface`: a new surface, with its `components` and `dataModel` inline.
  - `updateComponents`: replaces or adds components on an existing surface.
  - `updateDataModel`: changes the surface's data (`value: null` deletes).
  - `deleteSurface`: removes a surface.
- `agent`: which agent drew it. Optional to show.
- One turn can carry several `a2ui` frames. The text answer still arrives as `content` frames, and the `end` frame is unchanged.
- Show the surfaces with that turn's message. The usual text answer stays: the UI is in addition to it.

## Rendering with `@a2ui/react`

Packages: `@a2ui/react` and `@a2ui/web_core`, version 0.15, both Apache-2.0. React 18 is supported.

Our catalog id is `https://annotet.com/a2ui/catalogs/magnify/v1/catalog.json`. It holds A2UI's 18 basic components, which `@a2ui/web_core` draws out of the box, plus 90 components we implement ourselves. Register them all as one catalog under our id, the way A2UI's own React explorer extends the basic catalog (`typescript/renderers/react/a2ui_explorer/src/demo-catalog.ts` in github.com/a2ui-project/a2ui):

```tsx
import {Catalog, MessageProcessor} from '@a2ui/web_core';
import {basicCatalog, BASIC_FUNCTIONS} from '@a2ui/web_core/catalogs/basic/v1';
import {A2uiSurface} from '@a2ui/react';
import {magnifyComponents} from './a2ui/components'; // the 90 components below

export const MAGNIFY_CATALOG_ID = 'https://annotet.com/a2ui/catalogs/magnify/v1/catalog.json';

const magnifyCatalog = new Catalog(
  MAGNIFY_CATALOG_ID,
  '1.0',
  [...basicCatalog.components.values(), ...magnifyComponents],
  BASIC_FUNCTIONS,
);

// One processor per conversation. The second argument receives the user's actions.
const processor = new MessageProcessor([magnifyCatalog], action => sendAction(action));

// For each `a2ui` frame in the stream:
processor.processMessages(frame.messages);

// Render every surface (re-read processor.model.surfacesMap on onSurfaceCreated / onSurfaceDeleted):
// {surfaces.map(surface => <A2uiSurface key={surface.id} surface={surface} />)}
```

The import paths follow `@a2ui/web_core` at the repository head. Check them against the installed version.

A custom component is a zod schema plus a React render function, from `@a2ui/react` (see `custom-slider.tsx` in the same explorer):

```tsx
import z from 'zod';
import {createComponentImplementation} from '@a2ui/react';
import {DynamicStringSchema} from '@a2ui/web_core';

export const statApi = {
  name: 'Stat',
  schema: z.object({
    label: DynamicStringSchema,
    value: DynamicStringSchema,
    delta: DynamicStringSchema.optional(),
    trend: z.enum(['up', 'down', 'flat']).optional(),
    caption: DynamicStringSchema.optional(),
    tone: z.enum(['default', 'positive', 'negative', 'warning', 'info', 'accent']).optional(),
  }),
};

export const Stat = createComponentImplementation(statApi, ({props}) => (
  <div className="stat">
    <span>{props.label}</span>
    <strong>{props.value}</strong>
    {props.delta && <em data-trend={props.trend}>{props.delta}</em>}
    {props.caption && <small>{props.caption}</small>}
  </div>
));
```

- Data bindings (`{"@path": "/x"}`) and function calls are resolved for you. Input components get a setter, for example `props.setValue`, that writes back to the surface's data model.
- An `Action` property (`action`, `onClick`, `onSubmit`) arrives as a ready-to-call function. Calling it resolves its context bindings and emits the action to the processor's action handler.

## Button presses and forms

The processor's action handler receives an `ActionPayload`: `name`, `surfaceId`, `sourceComponentId`, `timestamp`, `context`, and optionally `userMessage`. Send it as the next chat request in the same conversation:

```ts
function sendAction(action) {
  postChat({
    lens_id, assistant_id, conversation_id,
    query: action.userMessage || labelOf(action.sourceComponentId),
    a2ui_messages: [{"version": "1.0", "action": action}],
  });
}
```

- A form's field values arrive in `action.context`: the agents bind each input to a data path and put those paths in the button's action context.
- The lens routes the action to the agent that drew the surface. The frontend sends every action to the same endpoint.
- The reply to an action is an ordinary turn: text, and often a new surface or an `updateDataModel` / `deleteSurface` for the old one.

## Components

The full schema of every component, with each property, its type and allowed values, is in `backend/services/a2a/runtime_src/src/a2a_mcp/prompts/a2ui/catalogs/magnify.json` in the magnify repository.

**Built in: 18, drawn by `@a2ui/web_core`, nothing to build.** AudioPlayer, Button, Card, CheckBox, ChoicePicker, Column, DateTimeInput, Divider, Icon, Image, List, Modal, Row, Slider, Tabs, Text, TextField, Video.

**To build: 90.**

| Group | Components |
| --- | --- |
| Layout (16) | Box, Grid, GridItem, Flow, FlowItem, Section, Spacer, Accordion, Carousel, CarouselItem, CarouselMediaItem, Popover, PopoverTrigger, PopoverContent, Tooltip, Pressable |
| Text (17) | Heading, Title, Caption, Label, Bold, Italic, Underline, Strikethrough, Blockquote, Quote, Code, CodeBlock, Markdown, Math, ShimmerText, Kbd, Link |
| Data and status (17) | Stat, StatGroup, DataTable, Table, TableSection, TableRow, TableCell, KeyValueList, ComparisonTable, Timeline, Agenda, Progress, RadialProgress, Rating, Badge, TagList, ListItem |
| Inputs (11) | Form, Select, Combobox, Switch, Radio, RadioGroup, SegmentedControl, ButtonGroup, ChipSelect, DatePicker, TextArea |
| Feedback (5) | Alert, Callout, Skeleton, EmptyState, PulseIndicator |
| People and media (9) | Avatar, AvatarGroup, ImageGallery, ImageGrid, VideoEmbed, Svg, Favicon, HtmlView, FlashcardFlip |
| Maps (5) | Map, MapView, RouteMap, LocationCard, PlaceList |
| Cards (10) | EntityCard, LinkCard, Citation, FollowUp, ProfileCard, EventCard, ReceiptCard, RecipeCard, WeatherCard, StockTicker |

There are no chart components. Charts stay with the Dashboard agent.

The most-used ones come first: Heading, Markdown, Stat, StatGroup, DataTable, KeyValueList, Badge, Alert, Callout, Form, Select, Switch, DatePicker, Grid and Section. A component the renderer doesn't know is reported as an error for that surface. Build those first.

## Rules

- **Open source only.** Use `@a2ui/react` and `@a2ui/web_core`. Do not add `@copilotkit/*` packages: they need CopilotKit's provider and runtime, and parts of them need a CopilotKit license key. The 90 schemas were adapted from CopilotKit's MIT-licensed playground catalog. Their MIT-licensed component code may be read or ported with credit, but not installed as a dependency. Credits and both licenses are in `catalogs/NOTICE` beside `magnify.json`.
- **Theming** is CSS variables (`--a2ui-*`, light and dark through `.a2ui-light` / `.a2ui-dark`). v1.0 has no agent-set theme, so the look is Beam's.
- **Surface ids** are unique within a conversation. Agents create a new surface for new content, or update or delete the one they drew. A `createSurface` with an id already showing is an error in v1.0.
- **Not saved yet:** lens-studio stores the turn's text, not its `a2ui` frames. Reloading a conversation shows the text answers only.

## Sample: a real frame from the oracle2 lens

"Find all orders for Globex Corp", answered by Data Retrieval (trimmed to the first components):

```json
{
  "type": "a2ui",
  "agent": "Data Retrieval Agent",
  "messages": [
    {
      "version": "1.0",
      "createSurface": {
        "surfaceId": "globex-orders",
        "catalogId": "https://annotet.com/a2ui/catalogs/magnify/v1/catalog.json",
        "components": [
          {"id": "root", "component": "Column", "children": ["title", "kpiRow", "orderTable", "followUp"]},
          {"id": "title", "component": "Heading", "text": "Globex Corp — All Orders",
           "subtitle": "9 order lines across 8 unique orders"},
          {"id": "kpiRow", "component": "Row", "children": ["orderCard", "lineCard", "valueCard", "holdCard"]},
          {"id": "orderCard", "component": "Card", "child": "stats1"},
          {"id": "stats1", "component": "Column", "children": ["orderStat"]},
          {"id": "orderStat", "component": "Stat", "label": "Unique Orders", "value": "8",
           "caption": "70010002, 70020002, 70030002, 70040002, 70050002, 70090002, 70090010"}
        ]
      }
    }
  ]
}
```

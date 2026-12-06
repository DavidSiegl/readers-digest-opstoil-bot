# The Teams web client's activity feed on the wire

Research for ticket `.scratch/teams/issues/07-channels-via-activity-feed.md`, done on 2026-12-06 without a
Teams tenant. Every shape below comes from open-source code or recorded shapes that talk to the
same internal chat service readers-digest already reads (`src/readers_digest/teams/web.py`). None of it is a
published API, and Microsoft can change it with any client release. Confirm it with `teams-probe` on a real
tenant before trusting it fully.

## Sources

All of them are from 2026 and target the new Teams client (`teams.microsoft.com/v2` and `teams.cloud.microsoft`).
Nothing older was needed. Pinned commits:

| Tag | Repository and commit | What it is | Evidence kind |
|---|---|---|---|
| **RT** | [danieldaeschle/rusty-teams@604b5f0](https://github.com/danieldaeschle/rusty-teams/tree/604b5f04288f0d1c584e93ca2a764f8aabfa894d) | Rust Teams client that issues requests from inside the signed-in Teams page | code, which cites the Teams client's own function names (`isActivityRead`, `markReadStatus`, `ChannelActivitiesPublisher`) |
| **OST** | [RandyNorthrup/ost@bd32bbd](https://github.com/RandyNorthrup/ost/tree/bd32bbd5524a9205e9d5e99b98e391af31a3a0b7) | Desktop Teams client | code plus a spec built from "Teams 26304's shared worker … and ost-test1's and OST Test 2's feeds, compared item by item with Teams" (2026-11-22 to 11-30) |
| **TIR** | [MohamedEslam04/teams-in-rust@061c97d](https://github.com/MohamedEslam04/teams-in-rust/tree/061c97dee6d6c38958584d6007736a63d2f11111) | Rust Teams client | `api/baselines/message_list.json`: a **recorded shape** (field names and value kinds merged over real responses, no values), first observed 2026-12-04 |
| **TL** | [theophile-wallez/teams-lite@f3cf4fa](https://github.com/theophile-wallez/teams-lite/tree/f3cf4fa879d93ba4afd4d41421f4c1c3858e3ccc) | Rust/web Teams client | test frames described as "captured from the tenant" (2026-07) |
| **CC** | [chrischall/microsoft-teams-mcp@f4f5f8a](https://github.com/chrischall/microsoft-teams-mcp/tree/f4f5f8a5493ec7776569f0bffbd02a9c9ab90f1b) | MCP server and a jq recipe book | prose, "Kinds seen live" |
| **MM** | [m0nkmaster/msteams-mcp@7bd835c](https://github.com/m0nkmaster/msteams-mcp/tree/7bd835ca62057f067dcc2dac55aeabea1c962e52) | MCP server | `docs/API-REFERENCE.md`, response samples with ids from a real tenant |
| **UC** | [satomasahiro2005/unicontext@e84ee05](https://github.com/satomasahiro2005/unicontext/tree/e84ee05a90a2e5f1aa2d8e2ff3dcc4ef115a9504) | research notes on Teams web | observed IndexedDB caches; marks wire claims as inferred |
| **MS** | [Microsoft Learn, "Deep link to a Teams chat"](https://learn.microsoft.com/en-us/microsoftteams/platform/concepts/build-and-test/deep-link-teams) (updated 2026-07-13) | official documentation | the deep link format only |

Checked and found irrelevant: [EionRobb/purple-teams@8673465](https://github.com/EionRobb/purple-teams/tree/867346535ffb98d82249bb7f0bc287472a09f286)
does not read the activity feed. It only treats `48:*` ids other than `48:notes` as notification buddies
(`teams_messages.c:1107`). Several of these projects are young and written with coding agents. They agree with each
other on almost every field, but treat a field that only one of them names as weaker evidence.

## 1. Endpoint and parameters

**The feed is the chat-service conversation `48:notifications`.** Every client above that shows the Activity
feed reads it there. None of them uses a separate activity or notifications service, CSA, or Trouter alone:

- RT [`crates/chatsvc/src/activity_feed.rs:12,112-116`](https://github.com/danieldaeschle/rusty-teams/blob/604b5f04288f0d1c584e93ca2a764f8aabfa894d/crates/chatsvc/src/activity_feed.rs#L112-L116):

  ```rust
  pub const ACTIVITY_FEED_ID: &str = "48:notifications";
  ...
  "https://teams.cloud.microsoft/api/chatsvc/{region}/v1/users/ME/conversations/{}",  encode(ACTIVITY_FEED_ID)
  ...
  "{}/messages?view=msnp24Equivalent|supportsMessageProperties&pageSize={PAGE_SIZE}&startTime=1"
  ```

  (`PAGE_SIZE = 200`, at most 3 pages, following `_metadata.backwardLink`.)
- CC [`skills/teams-fpx/references/chatsvc-recipes.md:88-92`](https://github.com/chrischall/microsoft-teams-mcp/blob/f4f5f8a5493ec7776569f0bffbd02a9c9ab90f1b/skills/teams-fpx/references/chatsvc-recipes.md#L88-L92):
  "The bell icon's feed is the conversation `48:notifications` (the listing leaves it out — read its messages by
  id)", with `"/users/ME/conversations/48%3Anotifications/messages?view=msnp24Equivalent|supportsMessageProperties&pageSize=200&startTime=1"`.
- OST [`src/api/activity.rs:98-100`](https://github.com/RandyNorthrup/ost/blob/bd32bbd5524a9205e9d5e99b98e391af31a3a0b7/src/api/activity.rs#L98-L100)
  uses `…/v1/users/ME/conversations/48:notifications/messages?pageSize={}&view=msnp24Equivalent` for work
  accounts. Teams free (personal accounts) has none and uses `…/users/ME/streams/notifications/messages` instead.
- TL and TIR use the same conversation. MM's
  [`src/api/chatsvc-activity.ts`](https://github.com/m0nkmaster/msteams-mcp/blob/7bd835ca62057f067dcc2dac55aeabea1c962e52/src/api/chatsvc-activity.ts)
  uses `?view=msnp24Equivalent&pageSize=…&syncState=…`.
- UC observed the client's IndexedDB store `activity-manager/feed-items` and infers, without having seen it on the
  wire, that "its server source is the `48:notifications` stream on chatsvc".

Nobody publishes a HAR of the official client requesting it. RT and OST name the client's internal functions that
act on it, so I rate "the new client reads `48:notifications`" as **high confidence**, not observed. The
Trouter push delivers new items as ordinary `NewMessage` events on that conversation (TIR `plans/activity.md`).

Request, in readers-digest's terms:

```text
GET {base}/users/ME/conversations/48%3Anotifications/messages?view=msnp24Equivalent%7CsupportsMessageProperties&pageSize=200&startTime=1
```

- `{base}` is the chat-service base that `web.py` already captures (`…/api/chatsvc/{region}/v1`, on either host).
  The same headers apply.
- `view`: `MESSAGES_VIEW` as used today works (RT, CC, TIR). OST, TL and MM use `msnp24Equivalent` alone and still
  get `properties.activity`, so the view does not gate it.
- `pageSize`: 200 is the largest anyone uses (MM: "max: 200"). `startTime=1` means from the beginning (RT, CC, TIR).
- Paging: the answer is `{messages: [...], _metadata: {backwardLink, syncState, …}}`, newest first. Follow
  `_metadata.backwardLink` for older pages (RT, CC). `_metadata.syncState` is a URL whose `syncState` query
  parameter can be passed back for increments (MM).
- The conversation itself, `GET {base}/users/ME/conversations/48%3Anotifications` (RT; TIR with
  `?view=msnp24Equivalent`), carries the read horizons (§3). It does not appear in the `/users/ME/conversations` list
  (CC).
- A missing feed answers 404 with `LocationLookupFailed` in the body (TIR `activity.rs:195`). TIR treats that as
  an empty feed.

Related system conversations with the same item shape: `48:mentions` (the @Mentions view, mentions only),
`48:threads` (followed threads), `48:saved`. TL's capture shows a `48:mentions` row with `"activityType":
"mentions", "activitySubtype": "mention"`. It does not carry replies, so it cannot replace `48:notifications`
for this ticket.

## 2. Item shape

One element of `messages`. The envelope is a chat-service message whose `content` is empty. The payload is
`properties.activity`. TL's frame, "mirroring a real `48:notifications` message captured from the tenant"
([`src/teams_activity.rs:225-251`](https://github.com/theophile-wallez/teams-lite/blob/f3cf4fa879d93ba4afd4d41421f4c1c3858e3ccc/src/teams_activity.rs#L225-L251)):

```json
{
  "id": "1784735081915",
  "composetime": "2026-07-22T15:44:41.9150000Z",
  "content": "",
  "contenttype": "text",
  "messagetype": "Text",
  "from": "https://fr.ng.msg.teams.microsoft.com/v1/users/ME/contacts/8:orgid:me",
  "conversationid": "48:notifications",
  "sequenceId": 15610,
  "properties": {
    "isread": "false",
    "activity": {
      "activityId": 141687964019,
      "activitySubtype": "sad",
      "activityTimestamp": "2026-07-22T15:44:41.414Z",
      "activityType": "reactionInChat",
      "count": "1",
      "messagePreview": "0 pause quoi",
      "sourceMessageId": 1784734634778,
      "sourceThreadId": "19:abc_def@unq.gbl.spaces",
      "sourceUserId": "8:orgid:bea5de00",
      "sourceUserImDisplayName": "Clément DELBARRE",
      "targetUserId": "8:orgid:me"
    }
  }
}
```

The envelope's `messagetype` is not a reliable indicator: `Text` in TL's notification frame, `RichText/Html` in its
mention frame. The kind is in `activity.activityType` / `activitySubtype`, never in `messagetype`. MM guesses the
kind from `messagetype` and HTML, which misses this. Envelope fields seen elsewhere are `version` (RT uses it as the
read-bookmark key, §3), `originalarrivaltime`, `clumpId` and `secondaryReferenceId` (MM), and
`properties.deletetime` on a deleted item (RT, OST, CC skip those).

### `properties.activity` fields

The kinds come from TIR's recorded shape ([`api/baselines/message_list.json`](https://github.com/MohamedEslam04/teams-in-rust/blob/061c97dee6d6c38958584d6007736a63d2f11111/api/baselines/message_list.json),
`always` = present in every recorded item). The meaning column cites the code that reads each field.

| Field | Kind (TIR) | always | Meaning |
|---|---|---|---|
| `activityType` | string | yes | the kind, see the table below |
| `activitySubtype` | string | yes | a mention's target (`person`, `channel`, `team`, `tag`, `everyone`), a reaction's emoji key (`like`, `heart`, `sad`, …), empty for replies |
| `activityId` | number | yes | the activity's id (RT falls back to the envelope `id`) |
| `activityTimestamp` | string, ISO 8601 UTC | yes | when it happened (RT, CC and OST fall back to `originalarrivaltime` / `composetime`) |
| `sourceThreadId` | string | yes | the conversation where it happened: a channel `19:…@thread.tacv2`, a chat `19:…@thread.v2` / `…@unq.gbl.spaces` |
| `sourceMessageId` | **number** | yes | the message that was posted or reacted to |
| `sourceReplyChainId` | **number** | no | in a channel, the root post of the thread. Equal to `sourceMessageId` when the item is the root post itself (OST spec, "Channels") |
| `sourceThreadType` | string | no | `chat` for chats. **`topic` or `space` for channels** (RT `server.rs:8` `CHANNEL_THREAD_TYPES = ["topic", "space"]`, the same in OST `activity.rs:656`) |
| `sourceThreadTopic` | string | no | the conversation's title. For a channel, the channel name: OST names a team's General channel from other fields, see §4 |
| `sourceThreadIsPrivateChannel` | string | yes | `"true"`/`"false"` presumably (values not recorded) |
| `sourceUserId` | string | yes | the actor's MRI, `8:orgid:<object id>` (`28:…` for an app) |
| `sourceUserImDisplayName` | string | no | the actor's display name (missing at times: MM says to resolve the MRI then) |
| `sourceAppDisplayName` | string | no | set when a bot or app acted |
| `targetUserId` | string | yes | the reader's MRI |
| `messagePreview` | string | yes | the message's text, truncated by the service (length unknown). CC: "may carry HTML" |
| `messagePreviewTemplateOption` | string | yes | e.g. `hasText`, `deleted`, `sentAFile`, `sentAnImage`, `sentACard`, `replyWithQuote`, `previewUnavailable` (RT `server.rs:150-168`) |
| `count` | string | no | how many actions are folded into the item (e.g. several reactions). RT parses it as a number, default 1 |
| `customTapAction` | string | no | a URL for app items |
| `sourceMessageVersion`, `sourceThreadRosterNonBotMemberCount` | number | no | not used by anyone |
| `activityContext` | object | yes | see below |

`activityContext` keys recorded by TIR (all strings): `ClumpId`, `ClumpType` (always), `ClumpTitle`,
`activityVersion` (always), `activityProcessingLatency` (always), `chatModalityType`, `location`,
`templateParameters`, `attributedToActor`, `parentMessagePreview`, `parentMessageSubject`, `parentMessageUserId`,
`parentMessageUserImDisplayName`, `repliesCount`, `followType`, `teamsAppId`, emoji keys such as `heart` and
`laugh`, and others. `location` and `templateParameters` are JSON text inside the string (OST `activity.rs:595`:
"`activity` (and its `activityContext`, and some of that's values) is JSON text, sometimes already an object").
`chatModalityType == "Conversational"` marks a threads-layout channel (OST). The `parentMessage*` keys
presumably describe the post being replied to (the names suggest it). No source documents them, so this is
**unconfirmed**.

### String or object, number or string

Parse defensively: every consumer does.

- `properties.activity`: an **object** in TIR's recorded shape (2026-12-04) and in TL's captured frames (2026-07).
  CC says it is "a JSON **string** (occasionally already an object)". RT and OST handle both. So it is both, depending
  on tenant or client version.
- `activityContext`: an object in TIR's shape. OST says it is sometimes a string.
- Ids (`activityId`, `sourceMessageId`, `sourceReplyChainId`): **JSON numbers** in TIR and TL. Some readers also
  saw strings (OST: "ids can come as numbers"). They are epoch-millisecond-sized integers (about 1.78e12), which
  are exact in a double, so `str(int(v))` is safe. Never treat them as floats.
- `count`: a string.

### Kinds

The `activityType`/`activitySubtype` pairs and how the sources classify them. "live" means a source says it saw
the pair on a real feed.

| What | `activityType` | `activitySubtype` | Evidence |
|---|---|---|---|
| @mention of the reader in a channel post | `mention` | `person` | CC live (`mention/channel\|person\|team`). RT `activity_mentions.rs:31` maps `person`/`tag` to personal |
| @team mention | `mention` | `team` | CC live. RT maps it to `MentionKind::Team` |
| @channel mention | `mention` | `channel` | CC live. RT maps it to `MentionKind::Channel` |
| @tag the reader is in | `mention` | `tag` | RT, OST (`activityContext.tagname` names the tag, OST `activity.rs:711-717`) |
| @mention in a chat | `mentionInChat` | `person` / `everyone` | CC live. TL/TIR fixtures |
| reply in a channel | `reply` | `""` | CC live (`reply/`). RT headline "replied to your post", OST headline "replied to message" (OST: "Teams has no 'replied to your message'") |
| reply in a channel thread the reader took part in | `replyToReply` | `""` | CC live. The meaning is inferred from the name only, see open questions |
| reply in a threaded chat | `replyInChat` | | RT, OST |
| reaction to a channel post | `reaction` | emoji key (`like`, …) | CC live (`reaction/<key>`) |
| reaction in a chat | `reactionInChat` | emoji key | CC live. TL capture (`sad`), TIR fixture (`heart`) |
| new post in a followed channel | `follow` | `channelNewMessage` | TIR `activity.rs:55`. RT maps `follow` to "posted" |
| added to a team | `teamMembershipChange` | `addedToTeam`, `promotedToTeamAdmin`, `teamShareTeamOwnerNotify` | RT, OST, UC (observed in the cache) |
| missed call, voicemail | `call` | `missedCall`, `voicemail`, `missedMeetingNudge` | CC live, OST |
| app / meeting notices | `msGraph`, `thirdParty` | app-defined (`privateMeetingCreated`, `recapIsReadyV2`, …) | CC live, OST |
| other names a single source lists | `mentionInCommunity`, `communityMention`, `communityReply`, `reactionInCommunity`, `like`, `likeInChat`, `dueReminder` | | RT, OST: their origin is unclear. TIR's list `teamMention`/`channelMention`/`everyoneMention` as *types* (`open-source.md` §3.9) contradicts the live `mention` + subtype form and looks speculative |

### Annotated skeletons

These are built only from the fields above. Ids and names are placeholders. The fields chosen per kind follow
the cited sources, but **no source shows a complete captured channel item of each kind**: the channel examples
combine TIR's recorded field set with RT's and OST's per-kind rules. Treat them as test fixtures to be checked
against a probe, not as captures.

**@mention in a channel post (a mention in a root post):**

```json
{
  "id": "1790000000500",
  "version": "1790000000500",
  "originalarrivaltime": "2026-12-01T09:00:00.500Z",
  "messagetype": "Text",
  "content": "",
  "conversationid": "48:notifications",
  "properties": {
    "isread": "false",
    "activity": {
      "activityId": 900000000001,
      "activityType": "mention",
      "activitySubtype": "person",
      "activityTimestamp": "2026-12-01T09:00:00.123Z",
      "sourceThreadId": "19:channel0000000000000000000000001@thread.tacv2",
      "sourceThreadType": "topic",
      "sourceThreadTopic": "Deployments",
      "sourceThreadIsPrivateChannel": "false",
      "sourceMessageId": 1790000000000,
      "sourceReplyChainId": 1790000000000,
      "sourceUserId": "8:orgid:00000000-0000-0000-0000-0000000000a1",
      "sourceUserImDisplayName": "Ada Example",
      "targetUserId": "8:orgid:00000000-0000-0000-0000-0000000000ff",
      "messagePreview": "Reader Name can you check the rollout?",
      "messagePreviewTemplateOption": "hasText",
      "activityContext": {
        "ClumpType": "…", "activityVersion": "…", "activityProcessingLatency": "…",
        "chatModalityType": "…"
      }
    }
  }
}
```

A mention inside a **reply** has `sourceMessageId` set to the reply's id and `sourceReplyChainId` to the root
post's id. The two differ.

**Reply to the reader's channel post:**

```json
"activity": {
  "activityId": 900000000002,
  "activityType": "reply",
  "activitySubtype": "",
  "activityTimestamp": "2026-12-01T10:00:00.000Z",
  "sourceThreadId": "19:channel0000000000000000000000001@thread.tacv2",
  "sourceThreadType": "topic",
  "sourceThreadTopic": "Deployments",
  "sourceMessageId": 1790003600000,
  "sourceReplyChainId": 1790000000000,
  "sourceUserId": "8:orgid:00000000-0000-0000-0000-0000000000a2",
  "sourceUserImDisplayName": "Grace Example",
  "targetUserId": "8:orgid:00000000-0000-0000-0000-0000000000ff",
  "messagePreview": "Done, it is live.",
  "messagePreviewTemplateOption": "hasText",
  "count": "1",
  "activityContext": { "parentMessagePreview": "…", "parentMessageUserId": "…", "repliesCount": "…" }
}
```

Here `sourceMessageId` is the reply and `sourceReplyChainId` is the reader's post (RT `server.rs:136-148`
`jump_target`, which opens the root in a channel; OST, "A channel item opens its post"). `replyToReply` has the
same shape. The `parentMessage*` and `repliesCount` context keys are recorded by TIR but not tied to `reply` by
any source.

**Reaction to the reader's channel post:**

```json
"activity": {
  "activityType": "reaction",
  "activitySubtype": "like",
  "activityTimestamp": "2026-12-01T11:00:00.000Z",
  "sourceThreadId": "19:channel0000000000000000000000001@thread.tacv2",
  "sourceThreadType": "topic",
  "sourceMessageId": 1790000000000,
  "sourceReplyChainId": 1790000000000,
  "sourceUserId": "8:orgid:…", "sourceUserImDisplayName": "…",
  "messagePreview": "<the reacted-to message>",
  "count": "1",
  "activityContext": { "like": "…" }
}
```

`reaction` in channels and `reactionInChat` in chats (CC). TIR records emoji keys (`heart`, `laugh`) as
`activityContext` keys, and its fixture has `"heart": "x"`. Their values are unknown.

**Team or channel mention:** identical to the personal mention, with `"activitySubtype": "team"` or `"channel"`
(CC live, RT). `sourceThreadId` is the channel where the post was written.

### Filter for ticket 07

Keep items where `sourceThreadType` is `topic` or `space` (or `sourceThreadId` ends in `@thread.tacv2`, the channel
id suffix CC uses) and the kind is `mention` (any subtype; `tag` and `team`/`channel` may deserve their own label)
or `reply`/`replyToReply`. Skip items with `properties.deletetime` or `messagePreviewTemplateOption == "deleted"`,
and items without `properties.activity` (CC: "the odd one with no `properties.activity`").

## 3. Read state

There are two levels. They disagree in details across sources, so the parser should honour both.

1. **Per item: `properties.isread`.** `"true"`/`"false"` as a string (CC, TL capture). TIR records the kinds `bool`
   and `string`. OST [`activity.rs:789`](https://github.com/RandyNorthrup/ost/blob/bd32bbd5524a9205e9d5e99b98e391af31a3a0b7/src/api/activity.rs#L789):
   "`isread` is a JSON boolean until the item is opened, then `"true"`". It may be absent (TIR's
   `missing_isread_is_unread` test, OST's 48:mentions note: "a new one has none"). Absent means unread.
2. **Per feed: properties of the `48:notifications` conversation** (GET the conversation, not `/messages`). RT
   [`activity_feed.rs:49-71,180-200`](https://github.com/danieldaeschle/rusty-teams/blob/604b5f04288f0d1c584e93ca2a764f8aabfa894d/crates/chatsvc/src/activity_feed.rs#L49-L71):

   ```rust
   /// `seen_ms`: the bell horizon (`consumptionhorizon`), `bookmark_ms`: Mark all as read (`consumptionHorizonBookmark`).
   /// Teams `isActivityRead` (module 804106): the item flag, or the Mark all as read bookmark at or after its version.
   pub fn is_read(&self, item: &ActivityItem) -> bool {
       item.read_flag || self.horizons.bookmark_ms >= item.version_ms
   }
   /// Teams `getUnreadMetadataInfo`: unread and newer than the bell horizon.
   ```

   Both properties are `"<a>;<b>;<c>"` strings. RT reads `consumptionHorizonBookmark` as written `0;<nowMs>;0`
   (it takes the second part when the first is 0) and `consumptionhorizon` by its first part. TIR reads
   `consumptionhorizon` as `<last read id>;<read time ms>;<client message id>` and takes the time ("The other Teams
   clients move this read position instead of flagging each item").

So: **an item is read if `isread` is true, or its envelope `version` is at or before the bookmark time.** The bell
horizon (`consumptionhorizon`) only decides what counts toward the badge. For the digest, "unread" means the
first rule.

Reading the feed marks nothing read (CC: "Reading the feed does not mark it read"). The client marks items read
with writes (§5), which `web.py` already blocks.

## 4. Fetching the post and building its link

**The post's text.** `messagePreview` is a truncated preview, sometimes HTML. For the whole post:

- One message: `GET {base}/users/ME/conversations/{urlencoded channel id}/messages/{messageId}` (MM
  `docs/API-REFERENCE.md` "Get Single Message": "Fetches a single message by ID with full content. No age/retention
  limit observed", with a sample from `19:abc@thread.tacv2` carrying `rootMessageId`). The answer is one message in
  the shape `chat.py` already parses (`messagetype`, `content`, `from`, `imdisplayname`, `composetime`,
  `properties.mentions`), plus `rootMessageId`. Use `sourceMessageId` for the mention or reply itself, and
  `sourceReplyChainId` for the post it belongs to.
- A window around it: `GET {base}/users/ME/conversations/{id}/messages/epochTimeStamp/{anchor}?pageSize=20&direction=BIDIRECTIONAL&includeMetadata=true`
  (RT `window.rs` test URL).
- The channel's messages: `GET {base}/users/ME/conversations/{channel}/messages?view=…` returns roots and replies
  together. A reply's `conversationLink` ends `;messageid=<rootId>`, and a root's root id is its own `id` (CC).
- A thread's own address is `{channel};messageid={root}` (literal `;`, root unencoded). RT and TL **POST** replies
  there, and CSA and Trouter use it in `conversationLink`. A **GET** of `…/conversations/{channel};messageid={root}/messages`
  to read one thread is plausible but **not confirmed by any source**: prefer the single-message GET.

**The deep link.** MS documents the channel message link:

```text
https://teams.microsoft.com/l/message/<channelId>/<messageId>?tenantId=<tenantId>&groupId=<groupId>&parentMessageId=<parentMessageId>&teamName=<teamName>&channelName=<channelName>&createdTime=<createdTime>
```

Example from the page: `…/l/message/19:3997a8734ee5432bb9cdedb7c432ae7d@thread.tacv2/1648741500652?tenantId=…&groupId=3606f714-…&parentMessageId=1648741500652&teamName=Product%20Launch&channelName=General&createdTime=1648741500652`.

Mapping to the activity item: `channelId` = `sourceThreadId`, `messageId` = `sourceMessageId`, `parentMessageId` =
`sourceReplyChainId` (equal to `messageId` for a root post, as in MS's example), `createdTime` = the message id
(MS's example uses the same epoch ms). `groupId` is the team's Microsoft 365 group id, which the item does not
carry. It is `teams[].teamSiteInformation.groupId` in the CSA `api/v3/teams/users/me` answer that readers-digest
already fetches (UC §3, TL `teams_read.rs:170`, RT `pins/teams.rs:180`). The channel is found among that team's
`channels[]` by id. `tenantId` is the tenant readers-digest already holds for chat links. m365crawl's builder
(`internal/teamsdesktop/map.go:217`) omits `groupId` and adds `context={"contextType":"channel"}`. Whether the new
client needs `groupId`/`teamName`/`channelName` to open the link is **untested**: MS documents them, so include
them.

Team and channel names: `sourceThreadTopic` gives the conversation's topic. OST names the place "Team › Channel"
from the thread's properties (`spaceThreadTopic` for the team, `topicThreadTopic`, else "General", OST spec
"Channels"). The CSA team list already gives both names by channel id, which is simpler.

## 5. Incidental: writes the client makes (for blocking)

Writes the official client is reported to make around the feed and chats. `web.py` aborts every non-GET to
`api/chatsvc` already. The ones on other hosts are listed for completeness.

| Write | Source | Notes |
|---|---|---|
| `PUT {chatsvc}/users/ME/conversations/48:notifications/messages/{id}/properties?name=isread` `{"isread":"true"}` | RT, OST, TIR | marks one item read when it is opened |
| `PUT {chatsvc}/users/ME/conversations/48:notifications/properties?name=consumptionHorizonBookmark` `{"consumptionHorizonBookmark":"0;<nowMs>;0"}` | RT | Mark all as read |
| `PUT {chatsvc}/users/ME/conversations/48:notifications/properties?name=consumptionhorizon` | OST ("Teams does this when the Activity view is shown"), TIR | opening Activity in the probe would trigger this |
| `PUT {chatsvc}/users/ME/conversations/48:mentions/messages/{id}/properties?name=isread` | OST | sent together with the notifications one |
| `PUT {chatsvc}/users/ME/conversations/{id}/properties?name=consumptionhorizon` | RT, CC | chat read position |
| `POST {chatsvc}/users/ME/conversations/{id}/messages` (also `Control/Typing`) | RT | |
| `PUT/POST presence.teams.microsoft.com/v1/me/endpoints/`, `/me/reportmyactivity/`, `/pubsub/subscriptions/{epid}` | RT, purple-teams | presence, not data |
| `POST teams.cloud.microsoft/registrar/prod/V2/registrations` | RT | Trouter push registration |
| `POST teams.cloud.microsoft/api/authsvc/v1.0/authz` | RT | token exchange: a read in effect, must not be blocked |
| `POST {csa}/…/conversationFolders`, `/pinnedChannels` | RT | pins and folders |

## 6. Open questions

1. **`reply` versus `replyToReply`.** Which is "someone replied to my post" and which is "someone replied in a
   thread I replied to"? RT's wording ("replied to your post") points to `reply` as the first, and OST says Teams
   itself only says "replied to message". Unconfirmed, medium confidence.
2. **String or object** for `properties.activity` and `activityContext`: both are seen. Fixtures should cover both.
3. **`isread` encoding**: string, bool, or absent. Cover all three.
4. **`sourceThreadType` for a channel**: `topic` and `space` per RT and OST (high agreement, no capture). `space`
   is presumably the team's General channel, since a team's id is its General channel's thread id. Inferred.
5. **Whether every channel reply carries `sourceReplyChainId`.** TIR records it as not always present. When it is
   absent, fall back to the fetched message's `rootMessageId`.
6. **Preview length and HTML**: how long `messagePreview` gets and when it holds HTML. Unknown. Strip tags
   regardless.
7. **Retention**: how far back `48:notifications` goes. RT reads at most 3 pages of 200. Unknown.
8. **Deep link parameters** the new client needs (§4). Untested.
9. Nothing here comes from a capture of a tenant with a channel @mention of each kind. The first `teams-probe` run on
   a real tenant with Activity open should record the skeleton of `48:notifications` (it matches `CHATSVC` and the
   `API` pattern in `web.py` already) and settle questions 1–5.

## Microsoft Graph, for orientation only

Graph has no way to read the activity feed: it can only send activity notifications
(`teamsActivity/send`, `activityType` and `templateParameters` there are app-defined). Graph's `chatMessage`
has `replyToId` (= `sourceReplyChainId`), `channelIdentity{teamId, channelId}` and `webUrl` (the deep link
above). The internal names differ, and nothing above depends on Graph.

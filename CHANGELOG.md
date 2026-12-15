# CHANGELOG

<!-- version list -->

## v0.57.1 (2026-12-15)

### Bug Fixes

- **sandbox**: Report host-priced cost for sandboxed model calls and document it (#199)
  ([#199](https://github.com/AnthusAI/Tactus/pull/199),
  [`57b9515`](https://github.com/AnthusAI/Tactus/commit/57b9515759f4294a1322eab29ff1f06e2727d66e))

### Documentation

- **agentcore**: Record the 37.6-minute background run on AWS (tcts-f9fd8b) (#190)
  ([#190](https://github.com/AnthusAI/Tactus/pull/190),
  [`ae52c60`](https://github.com/AnthusAI/Tactus/commit/ae52c60cf0e91074733db135e15ab686788b98ba))


## v0.57.0 (2026-12-12)

### Bug Fixes

- IDE frontend builds on Node 22, hides lifecycle events, sandbox runs report token usage (#189)
  ([#189](https://github.com/AnthusAI/Tactus/pull/189),
  [`424984c`](https://github.com/AnthusAI/Tactus/commit/424984c0f482c4b1808bdf70a19129b5a7c18473))

- Report every bad input together, including enum violations
  ([`3c9a80a`](https://github.com/AnthusAI/Tactus/commit/3c9a80acd171158006c43099525d4e30789b1ec1))

- **ci**: Build desktop apps on Windows despite colon-named Kanbus event files
  ([`9eead2b`](https://github.com/AnthusAI/Tactus/commit/9eead2bc54d05d6dee730bbb520fe01431c84bc1))

- **cli**: --real <name> overrides a mock the procedure declares
  ([`97f87a0`](https://github.com/AnthusAI/Tactus/commit/97f87a03374a0b0b5a94b502831c22533bac7350))

- **decisions**: Act on the blind docs test
  ([`e1d9046`](https://github.com/AnthusAI/Tactus/commit/e1d9046fb1bdd82870e7dcecc97303ef113c9d9b))

- **sandbox**: Stdio broker model calls with tools; token budget; IDE dev mode (#188)
  ([#188](https://github.com/AnthusAI/Tactus/pull/188),
  [`9f99e58`](https://github.com/AnthusAI/Tactus/commit/9f99e58d8bcb97dc0c60966b8c2a47cc240717b2))

- **security**: Harden IDE, procedure-shipped config, storage, resume state and broker (#182)
  ([#182](https://github.com/AnthusAI/Tactus/pull/182),
  [`e88da60`](https://github.com/AnthusAI/Tactus/commit/e88da60e06a3356820fe8dd182077e89862c5587))

- **security**: Tighten require, policy numbers, broker and IDE local listeners (#172)
  ([#172](https://github.com/AnthusAI/Tactus/pull/172),
  [`7249393`](https://github.com/AnthusAI/Tactus/commit/72493936c97915cc04773d5bb348e7fac30190e0))

- **tools**: Pass Lua arrays to tools as lists again
  ([`7136ec9`](https://github.com/AnthusAI/Tactus/commit/7136ec95c02233cd130c0ad9d0140e81bfba0988))

### Chores

- Close durability and validate epics
  ([`26204b2`](https://github.com/AnthusAI/Tactus/commit/26204b2f4dc07efc107f4de588ec78b8a3c6f29c))

- Close trace docs flag bug
  ([`c35fab7`](https://github.com/AnthusAI/Tactus/commit/c35fab7c6640529c4d6643f78a51278a54b71e07))

- Record Ryan's 2026-12-11 decisions (at-least-once default, defer durable Lambda, session adoption)
  ([`7d771a9`](https://github.com/AnthusAI/Tactus/commit/7d771a9ea8a7abf0fba124e548852ad121f88529))

- **board**: Close built decision stories
  ([`fac7b73`](https://github.com/AnthusAI/Tactus/commit/fac7b73507ccebe18b2533ff5d6c21b043ad46cb))

- **board**: Close built decision stories
  ([`c53788b`](https://github.com/AnthusAI/Tactus/commit/c53788b6e44ccad1e8bb73a5231218306c1cb037))

- **board**: Decision docs tasks in review; file blind-test rough edges
  ([`35c20d8`](https://github.com/AnthusAI/Tactus/commit/35c20d82157e8ee6e124e5e0bba803d50513d6bd))

- **board**: File decision models epic tcts-77510a
  ([`99861ba`](https://github.com/AnthusAI/Tactus/commit/99861ba70442f2ba8a0b3defc4da30d17b565eb3))

- **project**: Close coverage badge bug
  ([`ce84cd5`](https://github.com/AnthusAI/Tactus/commit/ce84cd51f1802b8cfdd65088f70050c2d188c062))

- **project**: Drop stray lock file
  ([`97d11fb`](https://github.com/AnthusAI/Tactus/commit/97d11fb1317b3dc419ca5134b3b8beaa05b1970c))

### Continuous Integration

- Add coverage workflow and badge script
  ([`fbba9f1`](https://github.com/AnthusAI/Tactus/commit/fbba9f111ec5b29f5990a2665203d91367315f63))

- Measure real coverage and publish the badge from it
  ([`4a0af7b`](https://github.com/AnthusAI/Tactus/commit/4a0af7b244a240fae4cb5b11a58a69b32eae0c9c))

- Probe Windows sparse checkout
  ([`2f4a6d8`](https://github.com/AnthusAI/Tactus/commit/2f4a6d8cb4ebf682a4446a1b774792ba9088241f))

- Remove Windows desktop probe
  ([`ee47790`](https://github.com/AnthusAI/Tactus/commit/ee47790923aedc5eee1ac14bab92705a761bb312))

- Temporary Windows desktop probe
  ([`4be12ce`](https://github.com/AnthusAI/Tactus/commit/4be12ceb24163a99accb6bc68a9ba0c9f1666c9c))

### Documentation

- AgentCore short runs are the supported AWS path; correct the durable pause quota
  ([`d161c56`](https://github.com/AnthusAI/Tactus/commit/d161c562d540aa2808dc265a36cd1375464d4f29))

- **decisions**: Say when tactus run uses a declared mock
  ([`a5862dd`](https://github.com/AnthusAI/Tactus/commit/a5862dd7e90837bd5df8b56638711c157145ccf1))

- **decisions**: Usage guide and references across the repo docs
  ([`a7ca642`](https://github.com/AnthusAI/Tactus/commit/a7ca6421a200138a1a01b4ac5f1b7dc3621d3727))

### Features

- Tactus validate reports unknown blocks, field types, keys and undefined names; add tactus doctor
  ([`f7e45cf`](https://github.com/AnthusAI/Tactus/commit/f7e45cf80e7f2ebb47672b5d25e35fa1806a2aa9))

- **agentcore**: Hosts load procedure source themselves, and runs can go on in the background
  (tcts-273ceb, tcts-f9fd8b) (#187) ([#187](https://github.com/AnthusAI/Tactus/pull/187),
  [`8ab47a0`](https://github.com/AnthusAI/Tactus/commit/8ab47a0efd3da5199a5d1cfa28d505ae3affa893))

- **decisions**: Decision block, question builders and provider adapters for Jev and OpenAI
  ([`0c81b42`](https://github.com/AnthusAI/Tactus/commit/0c81b42c4b1329fde380d85a843f0a2f14a69d75))

- **decisions**: Each Decision is a policy action whose answers are recorded
  ([`2c2411c`](https://github.com/AnthusAI/Tactus/commit/2c2411ca27c6e2e7fb818ececcddd8ba475d1dae))

- **decisions**: Scenario steps, sandbox broker path and configuration keys
  ([`adde5d2`](https://github.com/AnthusAI/Tactus/commit/adde5d2845b7fa6408d6e76215b36d2634b173ec))

- **hosts**: A Typesafe key secret for decisions on AWS hosts
  ([`36aa380`](https://github.com/AnthusAI/Tactus/commit/36aa38078d45bae98ef7f5060bec957bf15442dd))

- **skills**: A writing-tactus agent skill with a tested example
  ([`492104f`](https://github.com/AnthusAI/Tactus/commit/492104f6bd0d1c4f60f9d359103e5c88e9c63e28))

### Testing

- Align run error assertion with name=value wording
  ([`69bb0b0`](https://github.com/AnthusAI/Tactus/commit/69bb0b0a6c9930d5bd21a220c3234a70b45b6f0a))

- Fix stale feature fixtures flagged by undefined-name check
  ([`45c9ead`](https://github.com/AnthusAI/Tactus/commit/45c9ead4ec021cfaec3aceba1c1e584d9c311b9d))

- **decisions**: Real-provider integration tests; every answer carries refused
  ([`e77061a`](https://github.com/AnthusAI/Tactus/commit/e77061aee91444660d6a2627050c96f6cd08ec87))

- **decisions**: Unit tests, four runnable examples and formatting
  ([`85b0060`](https://github.com/AnthusAI/Tactus/commit/85b0060e5ec5964081dc9f8135a8fe8ba0e00409))


## v0.56.0 (2026-12-11)


## v0.55.0 (2026-12-10)

### Documentation

- Record red-team exercises 1 to 3 in the threat model review log (#160)
  ([#160](https://github.com/AnthusAI/Tactus/pull/160),
  [`cabdf5b`](https://github.com/AnthusAI/Tactus/commit/cabdf5b6d8227c01b3eb451da62ee62cba948a20))


## v0.54.2 (2026-12-08)

### Chores

- Regenerate poetry.lock for base dependency changes (#139)
  ([#139](https://github.com/AnthusAI/Tactus/pull/139),
  [`8646fab`](https://github.com/AnthusAI/Tactus/commit/8646fab6b2e9037c75df3d5a3fba1f19c7f58a9d))


## v0.54.1 (2026-12-08)


## v0.54.0 (2026-12-08)

### Bug Fixes

- **policy**: Log each denial once and name who requested it
  ([`4949b33`](https://github.com/AnthusAI/Tactus/commit/4949b33c911323849a31e52eeedf5f3621ceaa45))

- **sandbox**: Make the Lua sandbox match its documentation
  ([`263fefb`](https://github.com/AnthusAI/Tactus/commit/263fefb8b5be96ba36dec2dc125f875c30026eb1))

### Chores

- **deps**: Lock dogwood-aws
  ([`9e9b32c`](https://github.com/AnthusAI/Tactus/commit/9e9b32c48c592dcd324cbe46d15b02e01e73b1c9))

- **kanbus**: Mark policy milestones 4-7 in progress on PR 128
  ([`eecb4cc`](https://github.com/AnthusAI/Tactus/commit/eecb4cc9b67177f552d905c6c580a1827de26c60))

- **project**: Close sandbox conformance epic tcts-f200a2 after PR 129 merged
  ([`da6e214`](https://github.com/AnthusAI/Tactus/commit/da6e2142b8e622741eb28d9582a43bd3a57d0bbc))

- **project**: Mark operator policy milestone in progress
  ([`2a00a8b`](https://github.com/AnthusAI/Tactus/commit/2a00a8b4a7ece1d9051f1b4435c0a940e96454bc))

- **project**: Plan every milestone of the Dogwood policy initiative in detail
  ([`da46c92`](https://github.com/AnthusAI/Tactus/commit/da46c929c17a99a22ae507b05bbe69a6f2122411))

- **project**: Record policy-governed sandbox initiative tcts-26c411
  ([`8c99d99`](https://github.com/AnthusAI/Tactus/commit/8c99d99c2b1d5b74fec5f23e26294c24cb14512b))

- **project**: Replan the sandbox initiative around Dogwood in the runtime
  ([`1e1bd69`](https://github.com/AnthusAI/Tactus/commit/1e1bd69876093c1f86efee5ca438072140380b75))

- **project**: Sequence the sandbox initiative and add documentation work
  ([`3c71ac3`](https://github.com/AnthusAI/Tactus/commit/3c71ac3e17105a2f71d2cf2defa19a4bf912b5cf))

### Code Style

- Black
  ([`69b9c66`](https://github.com/AnthusAI/Tactus/commit/69b9c66c46fccc041f4f285704a7d8aa2c780293))

### Documentation

- **policy**: Usage page and example for milestone 3, every agent-caused action
  ([`39add40`](https://github.com/AnthusAI/Tactus/commit/39add40d153a2d3f23c236bc16a839cd2ebbb555))

- **policy**: Usage page and example for the operator policy layer
  ([`ccd5f6c`](https://github.com/AnthusAI/Tactus/commit/ccd5f6c50b48c3cca9bb42f00b80bf55df5d8888))

- **policy**: Usage page and hello-world example for Dogwood author policy
  ([`39518cb`](https://github.com/AnthusAI/Tactus/commit/39518cb07bd69a284a500c74633a3232c299b115))

- **policy**: Usage pages for policy history across pauses and the policy commands
  ([`081ef97`](https://github.com/AnthusAI/Tactus/commit/081ef97a5e5aba121a8fd735ba59b178f4ef3c73))

- **policy**: Usage pages for procedure code under policy and host-side decisions in Docker
  ([`ff927da`](https://github.com/AnthusAI/Tactus/commit/ff927da7f6821f3e9f8d459c7013bba179c7752e))

- **policy**: Use gpt-6-luna in the policy examples
  ([`944b77f`](https://github.com/AnthusAI/Tactus/commit/944b77f128946292dff702d0f82907c60f389199))

### Features

- **policy**: Accept-changed-policy flag and pause/resume test steps; example 83 passes
  ([`2bae7e8`](https://github.com/AnthusAI/Tactus/commit/2bae7e8b734a21b41848c99b451ef107b6999260))

- **policy**: Decide sandboxed runs' policy on the host through the broker
  ([`3d0c9ab`](https://github.com/AnthusAI/Tactus/commit/3d0c9abd1d677708970436d51d3a188d2a918b0a))

- **policy**: Enforce an author Dogwood policy on agent tool calls
  ([`08744aa`](https://github.com/AnthusAI/Tactus/commit/08744aa96158ac146a2199910259b156d4c5cb20))

- **policy**: Govern model, MCP, sub-procedure and human actions with Dogwood
  ([`ffaaf1b`](https://github.com/AnthusAI/Tactus/commit/ffaaf1b7b20fcd5ba05539d4f211f262ce494664))

- **policy**: Govern what procedure code does (files, web, models, host calls, direct tools,
  programs)
  ([`bb97c6f`](https://github.com/AnthusAI/Tactus/commit/bb97c6f9c95799264c0d4a59465be093d206c799))

- **policy**: Keep the policy history in run storage and restore it on resume
  ([`fc61ec2`](https://github.com/AnthusAI/Tactus/commit/fc61ec2710a034d43bb29ea9d3410e7711348115))

- **policy**: One decision point per policy layer, both must allow
  ([`048705d`](https://github.com/AnthusAI/Tactus/commit/048705dd86d72d5de97b373d6511fb99cdcdfc34))

- **policy**: Operator policy from the command line, configuration, IDE and tests
  ([`19251a7`](https://github.com/AnthusAI/Tactus/commit/19251a707ae8d372b8f7bc94bc67b40855dc9bd7))

- **policy**: Tactus policy validate, schema, explain, replay and export
  ([`1727e6e`](https://github.com/AnthusAI/Tactus/commit/1727e6e13a7d2b6c6d07828805833666e4781a85))

- **sandbox**: Forward Lua sandbox limits into Docker sandbox runs
  ([`b515316`](https://github.com/AnthusAI/Tactus/commit/b515316525c6434c3ea1d18b7aae129f97c134f1))


## v0.53.4 (2026-10-22)

### Bug Fixes

- An agent's declared output fields come back in their declared types
  ([`03802db`](https://github.com/AnthusAI/Tactus/commit/03802dbb9003c7f2a8ac300010dc77e91ccc0fa2))


## v0.53.3 (2026-10-22)


## v0.53.2 (2026-10-22)

### Bug Fixes

- Responses API calls record their duration
  ([`b473f12`](https://github.com/AnthusAI/Tactus/commit/b473f120a6793f95b8612d2b10d4ed93cee89b86))


## v0.53.1 (2026-10-22)

### Bug Fixes

- Agents with tools run on GPT-6 models through the Responses API
  ([`56a2952`](https://github.com/AnthusAI/Tactus/commit/56a2952c8305bb97c26155511e30757c02b75428))


## v0.53.0 (2026-10-21)

### Bug Fixes

- **agents**: Read the serialized output schema for instructions and validation
  ([`11dec5b`](https://github.com/AnthusAI/Tactus/commit/11dec5b917c49a85f80e06d10ea2cc66eab4e463))

- **agents**: Tell the model an agent's declared output fields
  ([`9aedea7`](https://github.com/AnthusAI/Tactus/commit/9aedea7dc524b7c8b8db1c84c9bc89df8a834fa9))

- **ci**: Push release commits as anthusbot so the main ruleset allows them
  ([`ddb6d1d`](https://github.com/AnthusAI/Tactus/commit/ddb6d1d0f81018e5284c90119d8e191c7a2bfe5e))

- **tools**: Accept plugin modules in .tac toolset definitions too
  ([`3fdd30e`](https://github.com/AnthusAI/Tactus/commit/3fdd30e10e3c8001f05c2c01a956567fbd951d4b))

### Code Style

- Black
  ([`80e4463`](https://github.com/AnthusAI/Tactus/commit/80e44636c16a47c3b4f5afe0ce341e2f8cc2544a))

- Black
  ([`355ed80`](https://github.com/AnthusAI/Tactus/commit/355ed80e28a78e3b95f79f51112345d15e3003d9))

### Continuous Integration

- Restore the Python 3.10-3.12 test matrix now that the repository is public
  ([`da95377`](https://github.com/AnthusAI/Tactus/commit/da953771f2b6218f610726653cf7a347718a993b))

### Features

- **tools**: Plugin toolsets can load tools from importable modules
  ([`707adc4`](https://github.com/AnthusAI/Tactus/commit/707adc4ccd33d811be29fc5ddeec2111408d7329))


## v0.52.0 (2026-08-03)

### Chores

- Close CI trigger task
  ([`8a6dcc8`](https://github.com/AnthusAI/Tactus/commit/8a6dcc896273aa9195b0a72fd7deb7d2b3bd53ef))

- Record CI trigger change handoff
  ([`587f46c`](https://github.com/AnthusAI/Tactus/commit/587f46c562a60f688fefa9bf6141942cf60feafd))

- **ci**: Limit quality checks to main PRs
  ([`4c09350`](https://github.com/AnthusAI/Tactus/commit/4c093501bdd0835b381f3e9b1cf5b3915145ac01))

- **project**: Record runtime delivery work
  ([`10bed3e`](https://github.com/AnthusAI/Tactus/commit/10bed3ea7bf0802ea0d31ca46c7f2bf4f5c88f52))

### Features

- **hitl**: Support structured agentless reviews
  ([`6e84354`](https://github.com/AnthusAI/Tactus/commit/6e843540ca7420a2a6f785b8b88fea19ee076ac9))

- **runtime**: Add durable external waits
  ([`3857c24`](https://github.com/AnthusAI/Tactus/commit/3857c24a931b9703f50895f0954fbfeaac9e8d05))

- **runtime**: Authorize bounded model attempts
  ([`ec25582`](https://github.com/AnthusAI/Tactus/commit/ec25582471c7624e0ca822d00e9f952bea6564de))


## v0.51.5 (2026-07-27)

### Bug Fixes

- **agent**: Avoid redundant interactive setup
  ([`5b5c081`](https://github.com/AnthusAI/Tactus/commit/5b5c0817a5aef0841da15adebae144163d9c63ea))

- **agent**: Expose supported runtime lifecycle APIs
  ([`09df162`](https://github.com/AnthusAI/Tactus/commit/09df162ffe3fff82a7085cdda58679b97b758136))

- **ci**: Allow pull request path filtering
  ([`edbf992`](https://github.com/AnthusAI/Tactus/commit/edbf992399b4408f1fa11fdf1725036259859af8))

- **release**: Pass automatic token
  ([`8398bca`](https://github.com/AnthusAI/Tactus/commit/8398bca5f42ae592060443fc0bb76875107e9276))

- **release**: Use configured GitHub token
  ([`1ebcd63`](https://github.com/AnthusAI/Tactus/commit/1ebcd632535fd1c585755310968629983f9ffb9e))

- **release**: Use workflow token
  ([`26c9afc`](https://github.com/AnthusAI/Tactus/commit/26c9afc1a1699b25f504d8278f216846ca1d16cd))

### Chores

- Close runtime dependency task
  ([`8cf2d96`](https://github.com/AnthusAI/Tactus/commit/8cf2d96482b03a7b74d1b1192797979e02a3b5a3))

- Close runtime dependency task
  ([`1cc725e`](https://github.com/AnthusAI/Tactus/commit/1cc725e37eab75914f762f7cc2887ae6849cabf1))

- Record dependency lock validation
  ([`ba390ec`](https://github.com/AnthusAI/Tactus/commit/ba390ec2b28e5c433674494a0a591c891cf87b74))

- Split runtime dependency extras
  ([`1d3f31b`](https://github.com/AnthusAI/Tactus/commit/1d3f31b6fb4620712db88532f5b0f24ab3e041e0))

- Update runtime dependency task
  ([`9a2cd24`](https://github.com/AnthusAI/Tactus/commit/9a2cd24ffe964088f24f4741204019c49aec011e))

- **deps**: Refresh lock after extras split
  ([`e846121`](https://github.com/AnthusAI/Tactus/commit/e846121dda0c6fad31a715153e5d8fb3d3bdf0ae))

- **deps**: Refresh poetry.lock for kanbus 0.18 constraints
  ([`59ef043`](https://github.com/AnthusAI/Tactus/commit/59ef0436dc420c627930326da7b9291bf151bb60))

- **project**: Record hosted verification
  ([`3a44cb6`](https://github.com/AnthusAI/Tactus/commit/3a44cb6bb44603dda8b80c3156801e901034033f))

### Performance Improvements

- Keep core runtime imports lightweight
  ([`f350fef`](https://github.com/AnthusAI/Tactus/commit/f350fef359881f16558f00ad81fba0cd31300e75))


## v0.51.4 (2026-06-12)


## v0.51.3 (2026-06-02)

### Bug Fixes

- Merge pull request #89 from AnthusAI/develop
  ([`77c7754`](https://github.com/AnthusAI/Tactus/commit/77c77547d9b81e8e46390645d4e6a9c50c2bfb8a))


## v0.51.2 (2026-05-26)


## v0.51.1 (2026-05-19)

### Bug Fixes

- Merge pull request #85 from AnthusAI/develop
  ([`17ce646`](https://github.com/AnthusAI/Tactus/commit/17ce646f1137a6b33807c41da3782ddc4804252b))


## v0.51.0 (2026-05-18)


## v0.50.0 (2026-05-18)

### Bug Fixes

- **runtime**: Tolerate partial declaration runtimes
  ([`5574bc1`](https://github.com/AnthusAI/Tactus/commit/5574bc1ee2a3c52c885201fc84aa75dac8488bd6))

### Code Style

- **runtime**: Format model primitive
  ([`6ea905a`](https://github.com/AnthusAI/Tactus/commit/6ea905a6793324cc20350b02985f5d7782d4d8ed))

### Features

- **runtime**: Unify model control defaults
  ([`a61b531`](https://github.com/AnthusAI/Tactus/commit/a61b531d5a9c5aa97bc61e8a9f8e32b281c0fc6d))


## v0.49.0 (2026-05-14)

### Bug Fixes

- **release**: Trigger semantic-release after non-releasable squash merge
  ([`1f62454`](https://github.com/AnthusAI/Tactus/commit/1f62454272dce63e98ffc243b97b22fb9d9d441e))

- **tcts-de549c**: Update examples to use native Lua iteration for MessageHistory
  ([`ffaed5e`](https://github.com/AnthusAI/Tactus/commit/ffaed5e977f3d2cb782096c3bde8e23f385b9ea7))

### Features

- **tcts-de549c**: Fix MessageHistory list return values for Lua iteration
  ([`bc6ce95`](https://github.com/AnthusAI/Tactus/commit/bc6ce951daabeac0bb7b171658efe7c0cf7fbb44))


## v0.48.1 (2026-05-06)


## v0.48.0 (2026-05-06)

### Features

- **agent**: Inject pending procedure steering
  ([`a52f34d`](https://github.com/AnthusAI/Tactus/commit/a52f34d7860761b1b66b3872a81d34840f8a506f))


## v0.47.0 (2026-04-30)


## v0.46.5 (2026-04-29)


## v0.46.4 (2026-04-29)

### Bug Fixes

- Remove obsolete uv.lock file, cleaning up project dependencies.
  ([`49020b6`](https://github.com/AnthusAI/Tactus/commit/49020b6e97da8cf76483197aa0ca566ebb8d69ee))


## v0.46.3 (2026-04-27)


## v0.46.2 (2026-04-20)


## v0.46.1 (2026-04-15)

### Chores

- **pm**: Record final kanbus closure artifacts for tcts-ec92c3
  ([`000c154`](https://github.com/AnthusAI/Tactus/commit/000c1543086db011e310281d6f2324b6af8eda90))


## v0.46.0 (2026-04-14)

### Bug Fixes

- Merge pull request #54 from AnthusAI/develop
  ([`0785e50`](https://github.com/AnthusAI/Tactus/commit/0785e5056ad4c6b37caebc88243e4764264fbd23))

- **agent**: Preserve done() tool recording from MCP execution path
  ([`c742f6d`](https://github.com/AnthusAI/Tactus/commit/c742f6df8012f4a54648922dc4e68ccccc1d28f0))

- **dspy**: Stable tool call IDs, orphan message cleanup, system_prompt_suffix
  ([`edbaf21`](https://github.com/AnthusAI/Tactus/commit/edbaf213ac37743441c12efded399397bb96e1a4))

- **dspy**: Tool history + ToolCall shape; demote chatty logs to DEBUG
  ([`0f62064`](https://github.com/AnthusAI/Tactus/commit/0f6206463dd2eae330c0031db8c49ae5390a3185))

- **llm**: Correct temperature handling for gpt-5 family models
  ([`bc61755`](https://github.com/AnthusAI/Tactus/commit/bc61755c3cf66409b4cbfbd90c5daeed3b0bafad))

- **mcp**: Accept **kwargs in tool_wrapper and defer tool_primitive lookup
  ([`fb0d041`](https://github.com/AnthusAI/Tactus/commit/fb0d041a86b739edda6d72949870ec957d496d13))

- **mcp**: Remove unused args_model variable to fix ruff F841 lint error
  ([`46d7ec9`](https://github.com/AnthusAI/Tactus/commit/46d7ec9b28fc4102df96b2cf945db98bc2405386))

- **runtime**: Preserve YAML procedure code in _registry_to_config
  ([`cf2e480`](https://github.com/AnthusAI/Tactus/commit/cf2e480875bdf808b1702c3db54bde8fd71b7945))

- **sandbox**: Add UTF-8 safe string overrides to prevent UnicodeDecodeError
  ([`12ac099`](https://github.com/AnthusAI/Tactus/commit/12ac099191fe27a43bafb19373f179661855e2f8))

### Chores

- **pm**: Add snyk security findings tasks
  ([`b9445a7`](https://github.com/AnthusAI/Tactus/commit/b9445a789f77465ca5a621c8139f685b0e07fa05))

### Features

- **cli**: Auto-load .env from cwd and procedure directory
  ([`0beb75e`](https://github.com/AnthusAI/Tactus/commit/0beb75e9c77b5662a2c3a43cdca335cb9e46397d))

- **cli**: Chat-mode transcript, subcommand routing, and logging cleanup
  ([`1195120`](https://github.com/AnthusAI/Tactus/commit/11951200e324b4065caa9f607723caa55b00fe7b))

- **dspy**: Model-aware temperature defaults and tactus logger isolation
  ([`35180e6`](https://github.com/AnthusAI/Tactus/commit/35180e6ed213917b0c53b524af4978ab4c26d680))

- **state**: Persist state mutations to storage backend via on_set callback
  ([`2db3c68`](https://github.com/AnthusAI/Tactus/commit/2db3c68c3e270d59a56d04790c93b00cbe9b168c))


## v0.45.3 (2026-04-06)


## v0.45.2 (2026-03-30)


## v0.45.1 (2026-03-27)

### Bug Fixes

- **deps**: Slim pydantic-ai runtime deps and restore evals for dev
  ([`2675abe`](https://github.com/AnthusAI/Tactus/commit/2675abefe082647b0cb23a993553a459ce7df119))

### Chores

- **pm**: Add new event and issue tracking for Tactus dependency stabilization
  ([`3938679`](https://github.com/AnthusAI/Tactus/commit/3938679ad97f686cd4bae546b5627d1eef693c33))

- **pm**: Add new JSON files for comment and state transition events in Tactus workflow
  ([`2d8186f`](https://github.com/AnthusAI/Tactus/commit/2d8186f5c5601c3b24b2557ab427d3162ef2de2b))


## v0.45.0 (2026-03-20)

### Bug Fixes

- Enhance release workflow and add event tracking
  ([`bce80fd`](https://github.com/AnthusAI/Tactus/commit/bce80fd27d1e59d16b45e7fe112fbda2e6d54aa0))

- Ruff unused variable
  ([`6a2e9e6`](https://github.com/AnthusAI/Tactus/commit/6a2e9e6695284639da30b3bf67a7312cbb57aab5))

- Stabilize cli defaults and tool conversion
  ([`b3420b6`](https://github.com/AnthusAI/Tactus/commit/b3420b6cb708b6e983f407061521922eb09e8adb))

- Tolerate missing host mcp config in IDE tests
  ([`6409fd1`](https://github.com/AnthusAI/Tactus/commit/6409fd10e8b1ef9abfe0d47cf047c2f53733540e))

- Update release workflow to use ANTHUSBOT_GH_TOKEN and add bypass actor for branch protection
  ruleset
  ([`bfb2992`](https://github.com/AnthusAI/Tactus/commit/bfb299203f9125ef562e5bec5beb56b61c87d5f7))

- **cli**: Pin click to 8.1.x for consistent CLI behavior
  ([`fe1a8d6`](https://github.com/AnthusAI/Tactus/commit/fe1a8d65b6963b25dd089e4b58b6099700da6ad2))

- **sync-rulesets**: Ensure bypass_actors defaults to an empty array in normalization functions
  ([`f51b7b0`](https://github.com/AnthusAI/Tactus/commit/f51b7b06e6ded35b2a2d4ae7736e76bfe6ee8c29))

### Chores

- **ci**: Update VSCode extension CI workflow to conditionally run steps based on relevant changes
  ([`7a3a6c6`](https://github.com/AnthusAI/Tactus/commit/7a3a6c6d80cfd5120104fba9f979caffbe648f6e))

- **deps**: Migrate root package to Poetry and align CI/test tooling
  ([`725bda9`](https://github.com/AnthusAI/Tactus/commit/725bda93c7c44061302a1c621e73b649e16d3757))

- **GitHub**: Add GitHub ruleset automation with sync workflow and desired-state configuration
  ([`4c9aa28`](https://github.com/AnthusAI/Tactus/commit/4c9aa28cd11b040ff5172f7ed274ffd169ca505e))

- **GitHub**: Enhance ruleset normalization in sync script
  ([`c5d0163`](https://github.com/AnthusAI/Tactus/commit/c5d01637952ee20bf19b762495c7cc16182b31cc))

- **GitHub**: Update ruleset sync workflow and remove deprecated script
  ([`941e231`](https://github.com/AnthusAI/Tactus/commit/941e231ee2b2b9583852615dc66129c62382aa44))

- **pm**: Add new event and issue files for Snyk dependency scanning compatibility and Poetry
  migration tasks
  ([`023894b`](https://github.com/AnthusAI/Tactus/commit/023894b24de8efaf6ba81641c79b769cbf7d9913))

### Code Style

- Format broker mcp changes
  ([`ae730e3`](https://github.com/AnthusAI/Tactus/commit/ae730e359a9728b21c0b4935bf23c784f07d0656))

### Features

- Broker-proxied MCP toolsets
  ([`cabec3f`](https://github.com/AnthusAI/Tactus/commit/cabec3f6623653505036076645bd821b4f365a0b))

- **deepgram**: Add enrich_timestamps() to stdlib
  ([`12545ad`](https://github.com/AnthusAI/Tactus/commit/12545adf8f4d2dae6e78021292559f948b4ea3a9))

### Refactoring

- Migrate release workflow to reusable semantic-release configuration
  ([`96bfae8`](https://github.com/AnthusAI/Tactus/commit/96bfae8b0296612365174870f6b2ca1c08928281))

- **GitHub**: Simplify ruleset sync workflow by using reusable workflow
  ([`ac4410b`](https://github.com/AnthusAI/Tactus/commit/ac4410b0e41506f273f46f090c1e8b772b3b82fb))

### Testing

- Allow sandbox runner kwargs
  ([`7040d43`](https://github.com/AnthusAI/Tactus/commit/7040d43aadd2be939b0706a27ceb67de4158c7a3))


## v0.44.1 (2026-02-25)

### Bug Fixes

- **ci**: Kanbus requires Python >=3.11, not >=3.10
  ([`42c9419`](https://github.com/AnthusAI/Tactus/commit/42c9419a555751aa986192c8ba29ffcd8afe8643))

- **ci**: Use env markers for black/kanbus Python 3.9 compat
  ([`88134a0`](https://github.com/AnthusAI/Tactus/commit/88134a02c5836302ea5698bbfc4a95630e5b59b5))

### Documentation

- Add Cursor Cloud specific instructions to AGENTS.md
  ([`2aecd3e`](https://github.com/AnthusAI/Tactus/commit/2aecd3e98cdb7f147459b3acecfa227aafc40597))

- Add Git Flow branching policy to AGENTS.md
  ([`727d9ec`](https://github.com/AnthusAI/Tactus/commit/727d9ecaeda26b5f81aaeafaa0b6177f161ca356))


## v0.44.0 (2026-02-24)

### Chores

- Format python sources with black
  ([`0f1c212`](https://github.com/AnthusAI/Tactus/commit/0f1c212b7ea33610287b00dd871ca738c79fa080))

### Features

- Announce deepgram stdlib release
  ([`0f1ab61`](https://github.com/AnthusAI/Tactus/commit/0f1ab614a9c4d09a81afa6b1dedcb4573304e090))


## v0.43.1 (2026-02-18)

### Bug Fixes

- Update package inclusion in build targets for sdist and wheel
  ([`572df1b`](https://github.com/AnthusAI/Tactus/commit/572df1b636c87c1d1a76d6948dfedcf1c8ebd841))


## v0.43.0 (2026-02-16)

### Documentation

- Fix mock mode internals description
  ([`c7d8268`](https://github.com/AnthusAI/Tactus/commit/c7d826869a6fc8574c61ab0c8a2419d30168be35))

### Features

- Move stdlib classifiers to tactus.text.classify
  ([`3545a1b`](https://github.com/AnthusAI/Tactus/commit/3545a1b4d116a0e028e0149012bb2f8463dd786f))


## v0.42.3 (2026-02-14)

### Bug Fixes

- **ci**: Retry electron-builder packaging (Tactus-8wv)
  ([`ae69cb7`](https://github.com/AnthusAI/Tactus/commit/ae69cb745b6920ebf078d887157040d25be476dc))


## v0.42.2 (2026-02-14)

### Bug Fixes

- **ci**: Add workflow concurrency to prevent release races (Tactus-74q)
  ([`b8db640`](https://github.com/AnthusAI/Tactus/commit/b8db640559d9f3e82006cedcbdcecbe5eead830f))


## v0.42.1 (2026-02-14)

### Bug Fixes

- **ci**: Gate desktop builds on release publish (Tactus-ci0)
  ([`8fb5645`](https://github.com/AnthusAI/Tactus/commit/8fb564555fa7f2ca2675f2edafa5a4766c4f4296))


## v0.42.0 (2026-02-13)

### Bug Fixes

- Include sandbox docker assets in package (Tactus-zch)
  ([`65f3f6f`](https://github.com/AnthusAI/Tactus/commit/65f3f6f87b013271583eb131805de22fa0a62e0a))

- Lint and format fixes for CI
  ([`d687029`](https://github.com/AnthusAI/Tactus/commit/d68702994357a537c6d4863c77ef44433cd78e28))

- Migrate NOAA fixture to new Biblicus metadata structure
  ([`9c1753f`](https://github.com/AnthusAI/Tactus/commit/9c1753f4692d965a09f5e1091444680f8299d19c))

- Type hints and unused variables for CI
  ([`fb8f7cb`](https://github.com/AnthusAI/Tactus/commit/fb8f7cb45d06f277bddb4dc705ad83226f62bb84))

- Use async/await instead of asyncio.run in async test
  ([`c4b003a`](https://github.com/AnthusAI/Tactus/commit/c4b003a1cb05d68cd13bbcbcbeac3c6cfd0e773f))

- Wrap mock_manager results in PredictionResult for API consistency
  ([`ca11a02`](https://github.com/AnthusAI/Tactus/commit/ca11a0242d36cab38be14f4616f4ab4b75274f46))

### Chores

- Close examples reorg task (Tactus-2pc)
  ([`a607ddf`](https://github.com/AnthusAI/Tactus/commit/a607ddfea333a781bc5f4b7e2804a75eb54b92f1))

- Close hitl message classification task (Tactus-pg9)
  ([`6778018`](https://github.com/AnthusAI/Tactus/commit/67780189d2783b45be8228d02c6b6a04f2cd73c6))

- Close leftover workspace review task (Tactus-dxk)
  ([`3684885`](https://github.com/AnthusAI/Tactus/commit/36848855bab5f8ba22ad34d2fe4881a793e152fd))

- Close model primitive backlog issue (Tactus-87f)
  ([`fcad2f4`](https://github.com/AnthusAI/Tactus/commit/fcad2f437f475bbc6fd22a89b4c6d836a16a932d))

- Format runtime and builtin steps
  ([`66a6340`](https://github.com/AnthusAI/Tactus/commit/66a63407f52a239354b58d6b2912652ac77b552c))

### Documentation

- Add comprehensive Model primitive status document
  ([`2f6e483`](https://github.com/AnthusAI/Tactus/commit/2f6e483d0a62a868a7a39954eda87c819c74732a))

- Add hf training hyperparameters example (Tactus-t41.3)
  ([`b677ceb`](https://github.com/AnthusAI/Tactus/commit/b677ceb33ecbe8437013e87ca592fa263bc3d03e))

- Add LLM classifier example using Model primitive
  ([`d2b3bda`](https://github.com/AnthusAI/Tactus/commit/d2b3bdaa480512954739865c3079a410e9dcd223))

- Add task dependency workflow summary (Tactus-f6a)
  ([`d9b8722`](https://github.com/AnthusAI/Tactus/commit/d9b872279389cf565ab674ad0b1a0ed37bdbb8a0))

- Update Model primitive status - Phases 0-3 complete!
  ([`3ff34bc`](https://github.com/AnthusAI/Tactus/commit/3ff34bc158c188f5848178ab8e76f8c6289ab824))

### Features

- Add agent hooks for prepare/filter/retry (Tactus-4eq)
  ([`2737f46`](https://github.com/AnthusAI/Tactus/commit/2737f464f194e466e81f092420f61d654aecfbad))

- Add agent skills loader and semantic assertions (Tactus-6aa Tactus-0vb)
  ([`a979b70`](https://github.com/AnthusAI/Tactus/commit/a979b70e47538377e083aff5f92451a4a41f91c4))

- Add chat message classification defaults (Tactus-pg9)
  ([`4868303`](https://github.com/AnthusAI/Tactus/commit/48683032ec39e784b873659ad3d88a08268d2562))

- Add CLI commands for model registry management
  ([`7dd74bb`](https://github.com/AnthusAI/Tactus/commit/7dd74bb2cfbb064bd209a703f21008732e491a10))

- Add cost tracking to HTTP backend
  ([`ebd6615`](https://github.com/AnthusAI/Tactus/commit/ebd6615a806ed01b72c4b2cfd261456606b3d2d2))

- Add cumulative cost tracking to Model primitive
  ([`821484a`](https://github.com/AnthusAI/Tactus/commit/821484a6f87b175a3a285951988395d27fd067f2))

- Add hf automodel backend and trainer (Tactus-pns)
  ([`d2f20d8`](https://github.com/AnthusAI/Tactus/commit/d2f20d841a7bc235f727b394ff882ac739027bc1))

- Add LLM backend for Model primitive
  ([`abf5dde`](https://github.com/AnthusAI/Tactus/commit/abf5ddea7e0bd47ee0685d83f14c890ebb2a3c05))

- Add model-based example tac files (Tactus-t41.4)
  ([`c844449`](https://github.com/AnthusAI/Tactus/commit/c844449e6c54ce36bfeb8bd4ecba51590bcc1dc6))

- Add PredictionResult wrapper with cost tracking
  ([`ddfa018`](https://github.com/AnthusAI/Tactus/commit/ddfa018e3a60bb2c10515da141b19436e7606105))

- Add Pydantic schema validation to Model primitive
  ([`6ca2608`](https://github.com/AnthusAI/Tactus/commit/6ca2608ac8966dd3aef748030d7dee41990c8403))

- Add registry backend for model versioning
  ([`bb1a576`](https://github.com/AnthusAI/Tactus/commit/bb1a576ff729e5ca62c8ce2884c60534973a48c6))

- Add trainable naive bayes model (Tactus-0g8)
  ([`f865202`](https://github.com/AnthusAI/Tactus/commit/f865202db3b5cf9b41299d35d34b768ac1fc5756))

- Define ModelRegistry protocol
  ([`a96bb4b`](https://github.com/AnthusAI/Tactus/commit/a96bb4b42383c882c2f511d6dea4e77938ba641e))

- Expose cost tracking in Lua
  ([`aa7b962`](https://github.com/AnthusAI/Tactus/commit/aa7b96205e4444d077a8e53c14fd9b7abc634413))

- Expose hf trainer hyperparameters (Tactus-5z8)
  ([`2a2af23`](https://github.com/AnthusAI/Tactus/commit/2a2af23f0d0a4c18510774883b3c2c7c931005fe))

- Implement LocalRegistry for model versioning
  ([`fcd0170`](https://github.com/AnthusAI/Tactus/commit/fcd017029cbb844ecafd45fed4fe41b808dfd99d))

### Testing

- Achieve 100% coverage on model-related code
  ([`81a3381`](https://github.com/AnthusAI/Tactus/commit/81a3381bd3d988dda7a419629c7017b47045adac))

- Improve test coverage for HTTP backend and types
  ([`9e6abd4`](https://github.com/AnthusAI/Tactus/commit/9e6abd4731e92d2bd3fcc914eac04e437bbaa404))


## v0.41.0 (2026-02-12)

### Bug Fixes

- Black formatting for CI
  ([`0c013c0`](https://github.com/AnthusAI/Tactus/commit/0c013c04240f2ac9a3b222c731aec6c9270b7531))

- Remove obsolete biblicus.migration import
  ([`05e854f`](https://github.com/AnthusAI/Tactus/commit/05e854f8d98a27cde36b6e78b728e08ab05c6b87))

- Restore message history transforms example for 100% spec coverage
  ([`7567551`](https://github.com/AnthusAI/Tactus/commit/756755124ed76bade6a1591bd8159fa987acb5ec))

- Tighten lsp semantic token matching
  ([`5a20106`](https://github.com/AnthusAI/Tactus/commit/5a201068c15ac153d551ee1ab77c6705e0e9a630))

### Chores

- Install and configure beads issue tracker
  ([`fdb0881`](https://github.com/AnthusAI/Tactus/commit/fdb08814c25557f9e60fb591bddb5108a95a7296))

- Sync beads metadata
  ([`bc97fe6`](https://github.com/AnthusAI/Tactus/commit/bc97fe66e87e563c931e2f94703299fec50a3217))

- Sync beads metadata
  ([`bf2570c`](https://github.com/AnthusAI/Tactus/commit/bf2570c221eec5bd8d6739da757e064d210d4c40))

- Track cleanup for uncommitted changes (Tactus-dxk)
  ([`a9ce6fa`](https://github.com/AnthusAI/Tactus/commit/a9ce6fae1ec1d0c65530ddbf9d7c95f2afa74771))

- Update beads export
  ([`83b3493`](https://github.com/AnthusAI/Tactus/commit/83b3493e36c348a672ac4ab09fb86e0b98e58021))

### Documentation

- Add beads workflow instructions
  ([`c7d1552`](https://github.com/AnthusAI/Tactus/commit/c7d15521f10c9ce476f0cb0dd0806c6c797fb647))

### Features

- Add task dependency demos and biblicus dev mount (Tactus-f6a)
  ([`2c55c7d`](https://github.com/AnthusAI/Tactus/commit/2c55c7d26540cdbbeff822cdbc0a2646a9cabedf))

- Add VSCode extension with LSP support
  ([`496bbf2`](https://github.com/AnthusAI/Tactus/commit/496bbf2ded6f47a1045ffc26101513623a4e578d))


## v0.40.0 (2026-02-05)

### Bug Fixes

- Avoid duplicate run dependency execution
  ([`f0ead11`](https://github.com/AnthusAI/Tactus/commit/f0ead110e30a97b9c229dee5efaec7008f486269))

- Normalize task kind aliases without biblicus
  ([`62296b7`](https://github.com/AnthusAI/Tactus/commit/62296b7528540f0079c73e7f64655a6bc05c1498))


## v0.39.0 (2026-02-05)


## v0.38.0 (2026-02-03)

### Bug Fixes

- Bump biblicus to 1.0.0
  ([`a96e41b`](https://github.com/AnthusAI/Tactus/commit/a96e41b18a8e151913bc7ab42170239e43783a29))

- Force mock mode for stdlib tests
  ([`0188472`](https://github.com/AnthusAI/Tactus/commit/01884727ca2ce5d666d5fca3d45a31df41489a7f))

- Keep biblicus mock markup in stdlib
  ([`f292aec`](https://github.com/AnthusAI/Tactus/commit/f292aec23383a7f63f1492903552a4679b3bf2e2))

- Restore event loop setup in channel tests
  ([`5567064`](https://github.com/AnthusAI/Tactus/commit/556706408ba608040bfe9fcc2b0673885f6fadad))

- Support python 3.9 in cli annotations
  ([`3cc339e`](https://github.com/AnthusAI/Tactus/commit/3cc339e2a056ddaef8ba53956ccc1810aaf32ec9))

- **deps**: Require biblicus>=0.16.1
  ([`5089507`](https://github.com/AnthusAI/Tactus/commit/5089507bb22ccdacd5ecb7b5b890c75843c75a6f))

- **deps**: Update pydantic-ai-slim dependency to pydantic-ai
  ([`53c1fe1`](https://github.com/AnthusAI/Tactus/commit/53c1fe16953caf9bde9ed06b3265c3ac9ec85cb6))

### Chores

- Allow manual release workflow
  ([`39f85c2`](https://github.com/AnthusAI/Tactus/commit/39f85c25b68dc4f585433364b76d75c56ce7a5dd))

- Trigger ci
  ([`b99aceb`](https://github.com/AnthusAI/Tactus/commit/b99aceb35214c005620a8651956ba2a1deeb1a71))

### Features

- Add task entrypoints and retriever task routing
  ([`2309f45`](https://github.com/AnthusAI/Tactus/commit/2309f4597685e1ae6b21d10c16eee8b7898f7999))

- Refine task CLI output and examples
  ([`15b1d32`](https://github.com/AnthusAI/Tactus/commit/15b1d32684095d0e12c8e8880c6342d55482ddc3))

- **context**: Add composable context engine
  ([`0c2b03a`](https://github.com/AnthusAI/Tactus/commit/0c2b03aef255944633a57860aefea6bbb63f6e11))

- **stdlib**: Add biblicus text tools
  ([`0623e22`](https://github.com/AnthusAI/Tactus/commit/0623e22b18e9091afce1fa2eb4e0d35e0d158b5a))


## v0.37.0 (2026-02-01)

### Bug Fixes

- Export BaseExceptionGroup
  ([`6391e98`](https://github.com/AnthusAI/Tactus/commit/6391e98eca65b359994970820e04b68a5c16a295))

- Stabilize mcp manager tests
  ([`4d9a695`](https://github.com/AnthusAI/Tactus/commit/4d9a695163ca62478994a1de27a186c98be09cd2))

### Features

- Support python 3.9
  ([`bcbdd60`](https://github.com/AnthusAI/Tactus/commit/bcbdd606b1c12abad0337fbe15b44c801a0c67b8))


## v0.36.0 (2026-01-31)

### Features

- Test CI on supported Python versions
  ([`37c1791`](https://github.com/AnthusAI/Tactus/commit/37c1791810690e26965415046fee02351415eeb5))


## v0.35.1 (2026-01-31)

### Bug Fixes

- **code**: Quality iteration.
  ([`6a456df`](https://github.com/AnthusAI/Tactus/commit/6a456df70c6a5e0338815079e75757cbe8b66af3))


## v0.35.0 (2026-01-31)

### Bug Fixes

- Expand coverage and harden cli paths
  ([`1b98486`](https://github.com/AnthusAI/Tactus/commit/1b9848629c54dd2655f428b13ca2c8d775cc395f))

- Update pydantic-ai dependency to pydantic-ai-slim
  ([`f4f54c1`](https://github.com/AnthusAI/Tactus/commit/f4f54c19d0969a8c54a9214e5f465bdfc55e95dc))

- Update pydantic-ai-slim dependency to include evals extra
  ([`d1af5d1`](https://github.com/AnthusAI/Tactus/commit/d1af5d101cd099b2806a12f0fef898170bfec597))

- **quality**: Imposing opinions.
  ([`d41d6b8`](https://github.com/AnthusAI/Tactus/commit/d41d6b805e9e7ff2373c58437c3d76306599ab2f))

### Chores

- Add markdown and jinja2 dependencies for documentation rendering
  ([`0a0b24f`](https://github.com/AnthusAI/Tactus/commit/0a0b24fe9400cc74724e1543d79a6e87f85e1b88))

### Features

- Add message history transforms
  ([`2263017`](https://github.com/AnthusAI/Tactus/commit/226301762526bdd9d3bc0e91a7401c8407e6b85e))

- **specs**: 100% test coverage!
  ([`4b913d6`](https://github.com/AnthusAI/Tactus/commit/4b913d65f952585392f368db70a6e730cfa204e6))


## v0.34.1 (2026-01-25)

### Bug Fixes

- Add local HITL components fallback
  ([`ddda4cd`](https://github.com/AnthusAI/Tactus/commit/ddda4cdb304a0e1d52007bc98e60fb45d00cc166))


## v0.34.0 (2026-01-25)

### Bug Fixes

- Address ruff warnings
  ([`8523ff0`](https://github.com/AnthusAI/Tactus/commit/8523ff0fb54a3cc961869cb243c27efca84fcd9b))

- Clarify sandbox defaults and CLI failures
  ([`1bdc1d9`](https://github.com/AnthusAI/Tactus/commit/1bdc1d9a5d9552a1972845646248746f2dfa35e6))

- Enable agent tool calling with DSPy native function calling
  ([`a76ea99`](https://github.com/AnthusAI/Tactus/commit/a76ea99d79732f6e39e242e733c3918cf7aca76c))

- Enable mocks for custom steps
  ([`b777f6b`](https://github.com/AnthusAI/Tactus/commit/b777f6b033f297ef6dc5ceae262a41b56d11b680))

- Enable real-time streaming for IDE agent responses
  ([`55266d7`](https://github.com/AnthusAI/Tactus/commit/55266d7b840bfa52121ec76a8353dd8d074f9760))

- Enforce sandbox defaults and PyPI image build
  ([`af17c15`](https://github.com/AnthusAI/Tactus/commit/af17c15d384cc475cb5128fcf0776eba522880ba))

- Make Classify primitive deterministic in BDD
  ([`0c58e55`](https://github.com/AnthusAI/Tactus/commit/0c58e554b46653abfa834d1a536ac964290428f4))

- Mock LLM classify examples in BDD
  ([`8277d3e`](https://github.com/AnthusAI/Tactus/commit/8277d3e99f8612bf3d65447ebe451f75337da715))

- Pass mock manager into BDD runtime context
  ([`76fd440`](https://github.com/AnthusAI/Tactus/commit/76fd4408e9afc58bf9c3116b25605f7ac0d30d89))

- Register generate agent mocks
  ([`6faf28c`](https://github.com/AnthusAI/Tactus/commit/6faf28c9f289eb45b633ae11d8a0e02311023c74))

- Stabilize stdlib generate specs
  ([`e6a00cb`](https://github.com/AnthusAI/Tactus/commit/e6a00cb494756ff5eeb07f3b55ec1a8e875a06ba))

- Update dependencies and improve CI configuration
  ([`a063fa5`](https://github.com/AnthusAI/Tactus/commit/a063fa59272e2192305c8a7806185f8fcb0bcafd))

- Update MockHITLHandler to accept execution_context parameter
  ([`14cd888`](https://github.com/AnthusAI/Tactus/commit/14cd888a4a6cdd05457158cb904a07cb14df4bb8))

### Chores

- Report stdlib scenario failures
  ([`7aa5093`](https://github.com/AnthusAI/Tactus/commit/7aa5093a7e98c217e32c3483d39e7d44820c24da))

### Code Style

- Apply black 26.1.0 formatting
  ([`d189f41`](https://github.com/AnthusAI/Tactus/commit/d189f4121ead45b4bb44599a9def9c40ef7c1983))

### Documentation

- Add brand theme and visual design policies
  ([`ca2ea2d`](https://github.com/AnthusAI/Tactus/commit/ca2ea2d388179b5bea4d4a4650b896d20fa7f974))

- Comprehensive checkpoint/resume testing summary
  ([`54b9ec9`](https://github.com/AnthusAI/Tactus/commit/54b9ec998492ab31e6065a4ae3777b7d5f1ece59))

- Document LLM checkpointing implementation
  ([`3906604`](https://github.com/AnthusAI/Tactus/commit/3906604e7f887a4cfe2e4e6557162527b61382d0))

- Mark Phase 2 complete, ready for Phase 3 IDE/SSE channel
  ([`8db044e`](https://github.com/AnthusAI/Tactus/commit/8db044e111f1a5d348179c54fe3b24be515ea7d9))

- Mark Test 3 (LLM Checkpoint/Resume) complete
  ([`6eb0043`](https://github.com/AnthusAI/Tactus/commit/6eb00435039a2d37107579eb5ab4c3a07374a46c))

- Update checkpoint testing status - Test 2 complete
  ([`b5b4bd8`](https://github.com/AnthusAI/Tactus/commit/b5b4bd818aaeb84a766c58ce9b0403e70b2899b5))

- Update status to Phase 4 testing, remove emojis
  ([`1392959`](https://github.com/AnthusAI/Tactus/commit/139295971b2575f26e4ee41ac2e243f7d65a5c24))

### Features

- Add modal cancellation handling with reopen capability
  ([`392660c`](https://github.com/AnthusAI/Tactus/commit/392660ca4a693975bbc463e38e3323ed9e53113a))

- Complete IDE HITL integration with SSE channel
  ([`5bf5e41`](https://github.com/AnthusAI/Tactus/commit/5bf5e4106a90b291cf6d331cd43e6f6c0fd1c9d8))

- Complete Phase 2 runtime integration with rich metadata
  ([`b265eb9`](https://github.com/AnthusAI/Tactus/commit/b265eb9b2bbb9f9e79b990b1c7664b6e0a547407))

- Complete unified HITL component registry architecture
  ([`4005ae7`](https://github.com/AnthusAI/Tactus/commit/4005ae7baa70c6bba18c9b14fc57dfc05f0d4f4a))

- Enable real-time container HITL and event streaming
  ([`a6e49ff`](https://github.com/AnthusAI/Tactus/commit/a6e49ff2bac5cae149bd4595c632e6b0b4863250))

- Implement DSPy native tool calling with Pydantic AI toolsets
  ([`f061f37`](https://github.com/AnthusAI/Tactus/commit/f061f374babbb15aaa2ba145ebffd536f2c02f55))

- Implement inline rendering for batched HITL inputs with registry architecture
  ([`9b520ba`](https://github.com/AnthusAI/Tactus/commit/9b520ba242afd15f26f452c0d41a59e864cb7bbe))

- Implement LLM checkpointing for transparent durability
  ([`15c0139`](https://github.com/AnthusAI/Tactus/commit/15c0139028f1c9da7eb7900450113ccf37871e93))

- Transparent durability for HITL with checkpoint/resume
  ([`46a3791`](https://github.com/AnthusAI/Tactus/commit/46a3791d6e8c130eb29e156ef029de2bb9ad3ced))

- **stdlib**: Implement standard library with classify, extract, and generate modules
  ([`a274a1e`](https://github.com/AnthusAI/Tactus/commit/a274a1e4407ff07eb51ca16f60403b1b4757b522))

### Testing

- Add LLM checkpoint/resume test procedure
  ([`88e06e5`](https://github.com/AnthusAI/Tactus/commit/88e06e56f21cbefe8f03491a74f545514eb88796))

- Add Test 4 and Test 5 procedures
  ([`d181355`](https://github.com/AnthusAI/Tactus/commit/d181355b9e4233fb54e9894b3f109f8dcfdefb6b))

- Add Tests 6-8 procedures and manual testing guide
  ([`9c27030`](https://github.com/AnthusAI/Tactus/commit/9c270305fc73036e4bb180ddccaf5f6f8291da7a))


## v0.33.0 (2026-01-18)

### Documentation

- Add installation instructions for unsigned macOS builds
  ([`bb34f44`](https://github.com/AnthusAI/Tactus/commit/bb34f44b389b0154801d79a9d23255068328945d))

### Features

- Improve unsigned app distribution based on research
  ([`34bc90e`](https://github.com/AnthusAI/Tactus/commit/34bc90ed6e25f4e58a4fefccbbc3c4220869dd3b))


## v0.32.2 (2026-01-17)

### Bug Fixes

- Use Python 3.13 in CI to match local working build
  ([`e2d2768`](https://github.com/AnthusAI/Tactus/commit/e2d276819759b7c8feb724f42145ab8553025b78))


## v0.32.1 (2026-01-17)

### Bug Fixes

- Add Flask and Flask-CORS to package dependencies for IDE server
  ([`a7ccb69`](https://github.com/AnthusAI/Tactus/commit/a7ccb6957c77628601407f53b8a41d074c6d5568))


## v0.32.0 (2026-01-17)

### Code Style

- Apply Black formatting to IDE server and config files
  ([`65641cc`](https://github.com/AnthusAI/Tactus/commit/65641cc4b806230c086dff071853d1527f82781d))

### Features

- Add authentication error dialog and automatic config reload
  ([`5f3dd95`](https://github.com/AnthusAI/Tactus/commit/5f3dd9572e545cfeb94c26af656ad1d36723cc43))


## v0.31.2 (2026-01-16)

### Bug Fixes

- Include litellm tokenizers and data files in PyInstaller bundle
  ([`b770f35`](https://github.com/AnthusAI/Tactus/commit/b770f35d79d097505b3022c53eb54e92383e037c))


## v0.31.1 (2026-01-15)

### Bug Fixes

- Only upload installer files (dmg/exe/AppImage) to release, not entire dist-electron directory
  ([`424e9e2`](https://github.com/AnthusAI/Tactus/commit/424e9e267be1972e1a2eed5d8c06961cc74e4c26))


## v0.31.0 (2026-01-15)

### Chores

- Merge origin/main
  ([`dd8c4d4`](https://github.com/AnthusAI/Tactus/commit/dd8c4d4aa08cf4d7aaf8be69e76309a66be36ec8))

### Documentation

- Add workaround for macOS Gatekeeper damaged app error
  ([`cbf9b38`](https://github.com/AnthusAI/Tactus/commit/cbf9b38a25a99d8f0ff8949e3a646ed69d276713))


## v0.30.0 (2026-01-15)


## v0.29.4 (2026-01-15)

### Bug Fixes

- Sync desktop app version with semantic-release version in filenames
  ([`212eec0`](https://github.com/AnthusAI/Tactus/commit/212eec0c179c6b1d3aa47b4d595be91db696f114))


## v0.29.3 (2026-01-15)

### Bug Fixes

- Ensure desktop builds fetch tags and attach to correct semantic-release version
  ([`679f132`](https://github.com/AnthusAI/Tactus/commit/679f1321a46809facfa0e0146907076f071478af))


## v0.29.2 (2026-01-15)

### Bug Fixes

- Upgrade Node.js to version 20 for desktop builds
  ([`f08380d`](https://github.com/AnthusAI/Tactus/commit/f08380da9f326667943e793f7aa73902d15d4d49))


## v0.29.1 (2026-01-15)

### Bug Fixes

- Add type module to tactus-desktop package.json for ES module support
  ([`7b0bdaa`](https://github.com/AnthusAI/Tactus/commit/7b0bdaa8272f010be73137ed1f727b0bfad48827))


## v0.29.0 (2026-01-15)

### Code Style

- Run black formatter on container_runner.py
  ([`9338945`](https://github.com/AnthusAI/Tactus/commit/93389452b4a059607e4d50535b8bac348c085ab1))

### Features

- **desktop**: Integrate Electron desktop builds into semantic-release workflow
  ([`77a1fbe`](https://github.com/AnthusAI/Tactus/commit/77a1fbe2e9807c1e6a6ad12c574cdae6f1687f73))


## v0.28.0 (2026-01-14)

### Bug Fixes

- Correct test assertions for protocol changes
  ([`79b1bdb`](https://github.com/AnthusAI/Tactus/commit/79b1bdb6d4fd1e5c6dd5e7bd0089d2049d05ede8))

- Disallow curried Tool syntax (#27) ([#27](https://github.com/AnthusAI/Tactus/pull/27),
  [`e5b25c2`](https://github.com/AnthusAI/Tactus/commit/e5b25c23f1ba50e1fed1b8a13fef77c172ed48ab))

- Enable TCP broker streaming with length-prefixed protocol
  ([`68d4d91`](https://github.com/AnthusAI/Tactus/commit/68d4d915316928b9ce180737259363b49f38788b))

- Mark broker integration tests to skip in CI
  ([`a34de74`](https://github.com/AnthusAI/Tactus/commit/a34de74f083a229c7e6480ac80984808e9d76207))

- Mark TCP broker integration tests to skip in CI
  ([`e8ecfa5`](https://github.com/AnthusAI/Tactus/commit/e8ecfa5216c19b7339e342c2e8682265f25a2808))

- Update DSPy agent tests for TactusResult API changes
  ([`aeb16f0`](https://github.com/AnthusAI/Tactus/commit/aeb16f0d0bd45481840bdc26cb1ecc1b4d46c8a7))

- Update TCP unit tests for length-prefixed protocol
  ([`803bcd8`](https://github.com/AnthusAI/Tactus/commit/803bcd87b294082b2e598be4c299a8840f2be6f6))

- **agent**: Make Raw the default module and case-insensitive matching
  ([`0cac3fa`](https://github.com/AnthusAI/Tactus/commit/0cac3fa75b3ee49b6e87221eea5d232b9e751ca7))

- **agent**: Return TactusResult with value and cost stats
  ([`c83f92d`](https://github.com/AnthusAI/Tactus/commit/c83f92dd561b553f7db8cf32cb9a93e9dfad1b20))

- **broker**: Handle async event emission from sync threads
  ([`340e288`](https://github.com/AnthusAI/Tactus/commit/340e28891bcaefb174d5d2babb34a16f0c3abd84))

### Chores

- Update GitHub Actions workflow for release process
  ([`310a5a5`](https://github.com/AnthusAI/Tactus/commit/310a5a5e07028257b04811d5a8e8e1fca2d34d90))

### Code Style

- Run black on test_mock_field_normalization.py
  ([`4522f4b`](https://github.com/AnthusAI/Tactus/commit/4522f4b7e2e093d3041cea086d84efcece5cb06f))

### Documentation

- Update sandboxing and broker defaults
  ([`9ac4dcc`](https://github.com/AnthusAI/Tactus/commit/9ac4dcc7f65b54ab1a516d190afc748c933ee6e8))

### Features

- Add default current directory volume mount
  ([`095c687`](https://github.com/AnthusAI/Tactus/commit/095c687c3758c01c2c93929f929a2e00045e831b))


## v0.27.0 (2026-01-11)

### Features

- **broker**: Brokered sandbox runtime MVP (secretless runtime container) (#24)
  ([#24](https://github.com/AnthusAI/Tactus/pull/24),
  [`f922432`](https://github.com/AnthusAI/Tactus/commit/f922432da5a881c5eceb7c1410276ab45264ddaa))


## v0.26.0 (2026-01-11)

### Features

- Improve logging UX and fs helpers (#26) ([#26](https://github.com/AnthusAI/Tactus/pull/26),
  [`a2a8704`](https://github.com/AnthusAI/Tactus/commit/a2a8704c1a0ab3b2cad45b9514af2152d12faa3b))


## v0.25.0 (2026-01-11)

### Features

- Add IDE preferences UI with config source tracking (#25)
  ([#25](https://github.com/AnthusAI/Tactus/pull/25),
  [`cedf64d`](https://github.com/AnthusAI/Tactus/commit/cedf64d87f1707305283d073710ee3c6b674c44a))


## v0.24.0 (2026-01-11)

### Code Style

- Format app.py with black
  ([`f3286ce`](https://github.com/AnthusAI/Tactus/commit/f3286ce6b6207fcc1eb15a30cd9e58763943a021))

### Features

- Add --version flag support to CLI
  ([`b7bbc52`](https://github.com/AnthusAI/Tactus/commit/b7bbc520fbd332764b61016d8e9edf03062fcf1d))


## v0.23.0 (2026-01-11)

### Features

- Add AI chat assistant to Tactus IDE with streaming and tool execution
  ([`81f544a`](https://github.com/AnthusAI/Tactus/commit/81f544a16e86a8f26b328583b432ad2f1ad26504))


## v0.22.0 (2026-01-10)

### Features

- **agent**: Add configurable `module` parameter for DSPy module selection (#21)
  ([#21](https://github.com/AnthusAI/Tactus/pull/21),
  [`0c93af0`](https://github.com/AnthusAI/Tactus/commit/0c93af0575d191be58ed0635ed236e359d8b35af))


## v0.21.1 (2026-01-10)

### Bug Fixes

- **ci**: Add --skip-existing to twine upload
  ([`7a1b369`](https://github.com/AnthusAI/Tactus/commit/7a1b369376ce68869b98f0faed877a52855b4459))


## v0.21.0 (2026-01-10)

### Bug Fixes

- Add Checkpoint.exists and Checkpoint.get
  ([`d652411`](https://github.com/AnthusAI/Tactus/commit/d6524115dea8de42559b94a1f35309f7538958e7))

- Add System.alert primitive
  ([`18ece11`](https://github.com/AnthusAI/Tactus/commit/18ece114eea760e97b07a493b7ee13eb27034516))

- Clarify summarization prompts are logged
  ([`423b912`](https://github.com/AnthusAI/Tactus/commit/423b912c590cd7e9702a0e9dbb76288f26cdfd4a))

- Clarify template namespaces and rendering
  ([`a33a383`](https://github.com/AnthusAI/Tactus/commit/a33a3831fb335b81d1e3152f5feb6d24f436bdb8))

- Expose agent Result usage and history
  ([`7f41286`](https://github.com/AnthusAI/Tactus/commit/7f412860f94c79a442fc8e86365f71ddddc9b58f))

- Handle string input in agent __call__ method
  ([`4af6ad5`](https://github.com/AnthusAI/Tactus/commit/4af6ad590cacb116885ce60ca93656c092f01435))

- Remove incompatible tests and skip deprecated YAML test
  ([`f96f084`](https://github.com/AnthusAI/Tactus/commit/f96f0842ceffa8176329b5553096c39ff1ba15d1))

- Standardize on TactusResult.value and fix agent mock lookup
  ([`a4e02c0`](https://github.com/AnthusAI/Tactus/commit/a4e02c0699a40461a2d0476e1359216d02a82616))

- Support message alias for agent calls
  ([`9a2b817`](https://github.com/AnthusAI/Tactus/commit/9a2b817478acf5848dad346fa9d0f0dd1a78eb86))

- **ci**: Only run twine upload when dist files exist
  ([`d490f55`](https://github.com/AnthusAI/Tactus/commit/d490f5527c8588666ffcafa67d13e195815c2856))

### Chores

- Update .gitignore to include tmp/ directory
  ([`1294360`](https://github.com/AnthusAI/Tactus/commit/1294360a261cec1ff8c35f8063ae2b652c340373))


## v0.20.0 (2026-01-09)


## v0.19.0 (2026-01-09)


## v0.18.0 (2026-01-09)


## v0.17.0 (2026-01-08)

### Bug Fixes

- Pass registry and mock_manager to DSPy agent creation
  ([`e86a069`](https://github.com/AnthusAI/Tactus/commit/e86a0690cba607507f4745106f8a609aab38c8f3))

- Remove unused Path import in test_script_mode.py
  ([`1c28430`](https://github.com/AnthusAI/Tactus/commit/1c28430502ac2f1c0b08f6456ec7374e9fc4252a))

### Code Style

- Format code with black
  ([`2fc1a07`](https://github.com/AnthusAI/Tactus/commit/2fc1a0734f639c3d502f4e96b0eb44703a3522c8))

### Testing

- Skip agent mock test in CI until mocking fully implemented
  ([`f46f183`](https://github.com/AnthusAI/Tactus/commit/f46f1834a616a8dfde31b9ee6cdb928264489b93))

- Skip DSPy agent mock test - assignment name interception not working
  ([`b7971d3`](https://github.com/AnthusAI/Tactus/commit/b7971d3d87dd07f43c98fcab524a5cad5848db5d))


## v0.16.0 (2026-01-07)

### Bug Fixes

- **tests**: Resolve ruff linting errors
  ([`892f73e`](https://github.com/AnthusAI/Tactus/commit/892f73eed13602cb6cb6328c363b1caa938db850))

### Code Style

- Format code with black
  ([`bdec5b8`](https://github.com/AnthusAI/Tactus/commit/bdec5b8836d7d95bd6531ede2c4f000e24e79764))

### Features

- **dspy**: Add comprehensive behavior specifications for DSPy integration
  ([`531167e`](https://github.com/AnthusAI/Tactus/commit/531167e2c423c605792f1e5ab3602f7eb05ab6d8))

- **dspy**: Add model_type parameter support for reasoning models
  ([`bf8cef3`](https://github.com/AnthusAI/Tactus/commit/bf8cef38e0e0674ccf1ebfac75a92c54e80b6d0c))

- **dspy**: Add model_type parameter support for reasoning models
  ([`0043293`](https://github.com/AnthusAI/Tactus/commit/00432937a11adc01a846909fe1ae9520cc927eab))

### Refactoring

- **examples**: Simplify agent example and add gpt-5-mini support
  ([`7e7934e`](https://github.com/AnthusAI/Tactus/commit/7e7934eb89508d100dbce5ebd497ddcefda7778d))


## v0.15.1 (2026-01-07)


## v0.15.0 (2026-01-07)

### Code Style

- Apply black formatting to dspy_integration_steps.py
  ([`2cda08d`](https://github.com/AnthusAI/Tactus/commit/2cda08dcbcb7a645093234608818e255b97ed857))

### Features

- Migrate Agent implementation from pydantic_ai to DSPy
  ([`691abfa`](https://github.com/AnthusAI/Tactus/commit/691abfa71799ef373c742fe92402fb280022ad1c))

### Breaking Changes

- None - all existing .tac files continue to work unchanged


## v0.14.0 (2026-01-07)

### Features

- Overhaul DSL syntax with CamelCase declarations and field builder pattern
  ([`92bac2c`](https://github.com/AnthusAI/Tactus/commit/92bac2cbb2c6afcc50258a48794424df92797f1e))

### Breaking Changes

- All declaration keywords are now CamelCase and type definitions use the new field builder pattern.


## v0.13.0 (2026-01-03)

### Bug Fixes

- **ide**: Correct inputs parameter handling in procedure execution
  ([`84e3ca4`](https://github.com/AnthusAI/Tactus/commit/84e3ca44bd36a9a8b8866a08f5d84ad48bb855ad))

### Chores

- Remove temporary IDE overhaul summary document
  ([`74e2257`](https://github.com/AnthusAI/Tactus/commit/74e2257a93c08f70b642cb2b98870f61445b2d02))


## v0.12.0 (2026-01-01)


## v0.11.0 (2026-01-01)

### Code Style

- Fix ruff linting errors
  ([`17c6aee`](https://github.com/AnthusAI/Tactus/commit/17c6aeeb34b3c743fe9b1990b8cdff617dcac9a8))

- Fix ruff linting errors and apply black formatting
  ([`846366d`](https://github.com/AnthusAI/Tactus/commit/846366db43f78c92d8559b32a98e4bd4b285c277))

### Features

- **checkpoints**: Add run boundaries and persistent event storage
  ([`73404b7`](https://github.com/AnthusAI/Tactus/commit/73404b7681c9a4b30c420228a2b116891a5ef014))

- **checkpoints**: Add run boundaries and persistent event storage
  ([`913d5bd`](https://github.com/AnthusAI/Tactus/commit/913d5bdf24900a214a18831fe8c3511f5115fa02))


## v0.10.0 (2025-12-26)

### Code Style

- Apply black formatting to determinism safety feature
  ([`1a88e88`](https://github.com/AnthusAI/Tactus/commit/1a88e88e975c70dee53305b6bf803bb354a43476))


## v0.9.0 (2025-12-26)


## v0.8.0 (2025-12-25)

### Chores

- Apply black and ruff linter fixes to Lua tools feature
  ([`67c5e9d`](https://github.com/AnthusAI/Tactus/commit/67c5e9d0b1ac554e90d85124b5a3bcf113e8d2c7))

### Code Style

- Apply black formatting to entire codebase
  ([`28e25dd`](https://github.com/AnthusAI/Tactus/commit/28e25dd42248a96e01d8331d9da17d1ec5d9d9e0))

### Features

- Implement comprehensive durable execution system
  ([`ff924e9`](https://github.com/AnthusAI/Tactus/commit/ff924e994073bcc71004d2fcde7bab60b38dcee9))

- Implement comprehensive durable execution system
  ([`672cb50`](https://github.com/AnthusAI/Tactus/commit/672cb50550c745117e99f4cc832c81d40a76e294))

### Breaking Changes

- Replace params/outputs syntax with input/output/state


## v0.7.0 (2025-12-16)


## v0.6.2 (2025-12-16)

### Bug Fixes

- Align tool implementation with Pydantic AI and numerous frontend improvements
  ([`4fa5649`](https://github.com/AnthusAI/Tactus/commit/4fa5649e7bd569b99ed2bff5504f145678b9ddfa))

- Skip MCP integration test when OpenAI API key not available
  ([`7b6894f`](https://github.com/AnthusAI/Tactus/commit/7b6894f577a62eb5ad0f2db8d8d7353209aaae83))


## v0.6.1 (2025-12-15)

### Bug Fixes

- Resolve Behave registry conflicts in e2e tests
  ([`ced4160`](https://github.com/AnthusAI/Tactus/commit/ced41603883ecba465008edf6a216d4d5e61000d))

### Code Style

- Format code with black
  ([`3f97cc1`](https://github.com/AnthusAI/Tactus/commit/3f97cc1dad1f3d3c01cb9e6c30e08da08e7409bb))


## v0.6.0 (2025-12-15)

### Bug Fixes

- Add pytest-xdist to dev dependencies for parallel test execution
  ([`d43be74`](https://github.com/AnthusAI/Tactus/commit/d43be740730479bd9f3e2eeefc8b9a96b14d4489))

- Clear Behave registry before AND after e2e tests
  ([`a430682`](https://github.com/AnthusAI/Tactus/commit/a4306825cb4322f7462b00c8d8e15137cb4affeb))

- Clear Behave registry before AND after each test
  ([`c83d1eb`](https://github.com/AnthusAI/Tactus/commit/c83d1eb532e306b71b31c2d4b821db7b10f1bd27))

- Disable pytest-xdist parallel execution due to Behave global state conflicts
  ([`612875e`](https://github.com/AnthusAI/Tactus/commit/612875e83e02e9bff8c6b74b52fc346f94504d2b))

- Enable streaming responses in CLI and add direct file execution
  ([`e53ee22`](https://github.com/AnthusAI/Tactus/commit/e53ee22b4c683b91774b484c19b6115f1e663f7b))

- Enable streaming responses in CLI and add direct file execution
  ([`47aab07`](https://github.com/AnthusAI/Tactus/commit/47aab07339c96cd8030c3a03bf22e4648b86f49c))

- Only clear Behave registry for tests that use it
  ([`67987aa`](https://github.com/AnthusAI/Tactus/commit/67987aadad1339c3ebb05d10c071a04ddb010d8f))

- Remove debug logging code from run_procedure_stream()
  ([`7a783b5`](https://github.com/AnthusAI/Tactus/commit/7a783b50f4881efb2eede7756613cf38d40dca21))

- Skip problematic Behave tests due to global registry conflicts
  ([`7f47c38`](https://github.com/AnthusAI/Tactus/commit/7f47c38fd9cbda63517b8e560bc7219c85942975))

- Update example file names in feature tests
  ([`e6bc0ae`](https://github.com/AnthusAI/Tactus/commit/e6bc0aeea6d26b30019146d7765ec3e36d0dd384))

- Use multiprocessing 'spawn' context to avoid Behave global registry conflicts
  ([`442816e`](https://github.com/AnthusAI/Tactus/commit/442816e7f8dc3ab4c95c53279e336a39d72eb01c))

- Use spawn context in evaluation_runner and fix iterations method call
  ([`83d8853`](https://github.com/AnthusAI/Tactus/commit/83d885341b31d4a6c25980a5c567ae652c7bddef))

- **tests**: Add simple per-turn tool control test and dynamic tool availability example
  ([`11c63c4`](https://github.com/AnthusAI/Tactus/commit/11c63c4190d78851b0ac462e6afa2368e1b62685))

### Code Style

- Format test_runner.py with black
  ([`96a177f`](https://github.com/AnthusAI/Tactus/commit/96a177fa8207d3bb5c4bdfc42fa1d9ba58e7de52))

### Features

- Add real-time LLM response streaming to Tactus IDE
  ([`3c45f29`](https://github.com/AnthusAI/Tactus/commit/3c45f29da47d1e8c7de26dfe9901ef5e37fb81d0))

- **streaming**: Support for streaming responses into the IDE.
  ([`2b5dac9`](https://github.com/AnthusAI/Tactus/commit/2b5dac9748d47071aceec61b1aa1d72fd7ea8032))


## v0.5.0 (2025-12-13)


## v0.4.0 (2025-12-13)


## v0.3.0 (2025-12-12)

### Bug Fixes

- Add missing fallback logging in LogPrimitive.debug()
  ([`26fc8d7`](https://github.com/AnthusAI/Tactus/commit/26fc8d74794afd38f9b421b4cffcf090f5b74340))

- Resolve ruff and black linter issues
  ([`4091d41`](https://github.com/AnthusAI/Tactus/commit/4091d416b00293f8f60d0a2a3997ab4a7c055172))

### Chores

- Add .tactus/config.yml to gitignore
  ([`bcc75f6`](https://github.com/AnthusAI/Tactus/commit/bcc75f66fb901c3845807663d816bcc5194c6026))

### Code Style

- Apply black formatting to all files
  ([`7f76e75`](https://github.com/AnthusAI/Tactus/commit/7f76e757a59687a12397032ba089f3eb40d1e99a))

### Features

- **BDD**: Tactus is BDD at the core. 🤘
  ([`66e8fb7`](https://github.com/AnthusAI/Tactus/commit/66e8fb7786a30e1a494d7339c4e473d95767288f))

### Refactoring

- Remove deprecated description() construct from DSL
  ([`380ac5f`](https://github.com/AnthusAI/Tactus/commit/380ac5f164d71ba48bd6462644a8f958a50a4053))


## v0.2.1 (2025-12-12)

### Bug Fixes

- Add PyPI upload step to release workflow
  ([`1849407`](https://github.com/AnthusAI/Tactus/commit/1849407c1b14683bc137390bab08173118664557))


## v0.2.0 (2025-12-11)

### Documentation

- Add AI agent guidelines for semantic release
  ([`daa1736`](https://github.com/AnthusAI/Tactus/commit/daa173665f888dce5de423e72f6dab909b95b632))

### Features

- Migrate to pure Lua DSL and add Electron-based IDE
  ([`5d91807`](https://github.com/AnthusAI/Tactus/commit/5d91807e770bbb5f6203407239eb9da8ee44aac8))

### Breaking Changes

- Workflow format changed from YAML+Lua (.tyml) to pure Lua DSL (.tac.lua)


## v0.1.0 (2025-12-11)

- Initial Release

## v0.0.0 (2025-12-11)

- Initial Release

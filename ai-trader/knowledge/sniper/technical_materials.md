# Memecoin sniper bots: technical materials, tools, open source, data APIs, and how retail bots compete (as of Dec 2026)

Scope note: research was done by web search and page fetches only. No code was downloaded or run. Many hits were vendor blogs that sell sniper bots or RPC infrastructure. Their latency and win-rate numbers are self-reported and are marked as such.

## 1. How sniper bots detect launches and execute trades, and who wins the latency race

### Takeaway
The pipeline in the TikTok video (new pair, contract check, holders, dev/LP, anti-MEV buy, trailing sell) matches the standard design. But the stage that decides profit is detection and inclusion latency, and it is won by co-located infrastructure that pays the highest tips. On Solana that means Yellowstone gRPC plus Jito or multi-relay sends with pre-built transactions. On Ethereum it means block-0 bribe bundles routed to dominant builders. On Base it means priority-fee bids inside 200 ms blocks. A retail bot on a public RPC is structurally late. Peer-reviewed and preprint evidence says that following the earliest visible buyer signals loses money out of sample.

### Cited Findings
**Solana detection and execution**
- The common open-source design subscribes to Yellowstone gRPC to detect new pump.fun token creations in near real time and prepares buy transactions ahead of time. — [anshuman008/pumpfun-grpc-sniper (GitHub)](https://github.com/anshuman008/pumpfun-grpc-sniper)
- Vendor claim (RPC Fast): pump.fun sniping in 2026 needs four infrastructure layers totaling under 50 ms: detection, pre-built transactions, multi-relay submission, and co-location. Its own benchmark over 240+ pump.fun migration events claims under 35 ms detection-to-submission from co-located nodes and slot-0 landing on about 89% of events. This is a self-reported vendor benchmark. — [RPC Fast blog](https://rpcfast.com/blog/how-to-launches-snipe-pump)
- Vendor claim: filtered Yellowstone streams have 30–80 ms p50 latency from slot confirmation to client callback. — [Subglow gRPC](https://subglow.io/grpc)
- Polling-based or browser-based detection is reported to lag on-chain creation by 200–1000 ms. Cross-region hops add an estimated 80–150 ms or more. These are secondary or vendor figures. — [ai-frb pump.fun sniper blueprint](https://ai-frb.com/blog/pump-fun-sniper-blueprint-2026); [RPC Fast](https://rpcfast.com/blog/how-to-launches-snipe-pump)
- Jito bundles land only when the slot leader runs Jito-Solana. That is why serious snipers send over several paths. — [ai-frb blueprint](https://ai-frb.com/blog/pump-fun-sniper-blueprint-2026)
- **Jito facts from the official docs:**
  - Bundle mechanics: bundles hold at most 5 transactions, run sequentially, and are atomic (all or nothing) within the same slot. The minimum tip is 1000 lamports, which "may not be enough" under high demand. There are 8 tip accounts (`getTipAccounts`); pick one at random. Bundle auctions run in parallel ticks of about 50 ms.
  - Fees: for `sendTransaction`, Jito suggests about 70% priority fee and 30% Jito tip. For `sendBundle`, only the tip matters. A returned `bundle_id` does not mean the bundle landed; check `getBundleStatuses`.
  - Rate limit: the default is 1 request/sec per IP per region. Regions are Amsterdam, Dublin, Frankfurt, London, NY, Salt Lake City, Singapore and Tokyo.
  - Leak risk: bundles can be "unbundled" during uncled or skipped-slot events. Jito advises putting the tip inside the strategy transaction rather than in a standalone tip transaction. — [Jito docs: Low Latency Transaction Send](https://docs.jito.wtf/lowlatencytxnsend/)
- Jito shut down its own public mempool in March 2024 after a wave of sandwich attacks. This is a secondary source. — [mevdao.org explainer](https://mevdao.org/blog/solana-mev-bots-explained-jito-bundles-vs-flashbots-on-ethereum)

**Ethereum: block-0 sniping and private orderflow**
- **Flashbots Protect basics:** Protect sends transactions to a private Flashbots mempool, so bots cannot see them before inclusion. It has revert protection: a transaction is included only if it does not revert, so failed transactions cost no gas. It offers MEV refunds and gas-fee refunds, and a fast mode at `rpc.flashbots.net/fast`. Related docs sections: MEV-Share, MEV-Boost, Builders, `eth_sendPrivateTransaction`, rate limits. — [Flashbots Protect docs](https://docs.flashbots.net/flashbots-protect/overview)
- Protect versus MEV-Share: Protect shields a transaction but pays no rebate. MEV-Share pays a rebate but exposes the transaction (via hints) to searchers, who back-run it with partial bundles. These are secondary explainers. — [spark.money comparison](https://www.spark.money/tools/mev-protection-tool-comparison); [Flashbots forum](https://collective.flashbots.net/t/flashbots-protect/507)
- **Block-0 economics (analysis by "juggernaut", reprinted by Gate Learn):**
  - Market share: Banana Gun won about 88% of first bundles among Telegram bots from June to October 2023, against 7% for Maestro. Other reprints cite over 90% in November 2023.
  - How it worked: users paying the highest bribes got in first, and smaller bribers became their exit liquidity. Over about 3,500 blocks (Dec 2023 to Mar 2024), the bundles were routed almost exclusively to Titan Builder. Of 4,466.89 ETH paid by Banana users, 2,915.65 ETH reached proposers.
  - Scale: Telegram bots made up 20–30% of Ethereum transactions and about 9.4% of volume by June 2024.
  - Caveat: the kickback and frontrunning allegations are estimates built on a 50-50 split assumption and are not proven. — [Gate Learn reprint](https://www.gate.com/learn/articles/how-the-banana-gun-siphoned-millions-of-dollars-from-users-and-ethereum-validators/3815); [BlockBeats](https://en.theblockbeats.news/news/54482)
- Banana Gun self-reports an 88% ETH first-block snipe rate in 2026. Review sites repeat the figure without verifying it. — [CoinCodeCap](https://coincodecap.com/banana-gun-bot-sniper); [mevdao comparison (competitor vendor)](https://mevdao.org/blog/banana-gun-vs-maestro-vs-mev-dao-eth-sniping-compared)

**Base**
- **Ordering (official Base docs):**
  - Blocks: Base now builds a full canonical block every 200 ms, and transactions inside a block are ordered by priority fee.
  - Snapshot rule: the builder snapshots the transaction pool when a block starts building. A transaction that arrives later waits for the next block, whatever its fee.
  - Visibility: there is no public P2P mempool, and nodes forward to the sequencer. Your RPC provider or relayer sees your transaction first and may share or sell that flow.
  - Reaction window: "Early Broadcast" gives searchers about 80 ms to react to block B and land in B+1.
  - The docs describe no MEV-protection product; their only advice is to use a trusted RPC. — [Base docs: Transaction Ordering](https://docs.base.org/base-chain/network-information/transaction-ordering)
- Note the docs conflict: other Base pages and press describe "Flashblocks", 200 ms sub-block priority-fee auctions within 2 s blocks. Base's docs now describe 200 ms full blocks. — [Base Flashblocks FAQ](https://docs.base.org/base-chain/flashblocks/faq)
- **JESSE launch case (Nov 2025):** bots detected the token-deployment transaction in the first flashblock and bid high fees to land in the next one, inside the same on-chain block. One wallet spent about $191k for 7.6% of supply and paid over $44k in priority fees. Two snipers netted about $1.3M. — [CoinDesk](https://www.coindesk.com/business/2025/11/21/snipers-made-usd1-3m-on-jesse-pollak-s-creator-coin-debut-on-base)
- Academic: a study of Flashblocks priority-gas-auction cadence finds that a higher-fee transaction reverts behind an earlier lower-fee winner in 1.9–2.7% of contested opportunities by value (an upper bound). — [arXiv 2610.03922](https://arxiv.org/html/2610.03922)

**Evidence on whether retail can win**
- **Early-buyer study, pump.fun (Gafarov, Oct 2026):**
  - Data: 200,443 launches, 15.85M curve trades and 51M SOL transfers over 88.3 h, with 23,710 wallet groups identified.
  - Insiders: group members buy earlier and extract more cash than a placebo set. Late buyers' net cash flow is negative.
  - Following them: "A follower entering at the earliest group signal loses money out of sample in all 32 configurations." That is no better than random entry. The author also warns that some evaluation errors make the same data look profitable. — [arXiv 2610.39458](https://arxiv.org/abs/2610.39458)
- **Sniper cohorts:** a separate paper identifies 1,012 persistent wallet rings among first buyers on pump.fun. A correction notice exists, so check the current version before quoting figures. — [arXiv 2607.02795](https://arxiv.org/pdf/2607.02795); [ResearchGate listing](https://www.researchgate.net/publication/408521585_Coordinated_Sniper_Cohorts_on_Pumpfun_Detection_of_1012_Persistent_Wallet_Rings_and_the_Limits_of_Naive_Causal_Inference_for_First-Hour_Buyer_Flow)
- **Copy-trading defense (WWW'26):** copy trading is exploited by bots that front-run, hide positions and fake sentiment. The authors' LLM multi-agent defense reports only about 3% average copier return per meme coin "under realistic market frictions". — [Luo, Feng, Xu, Liu, arXiv 2601.08641](https://arxiv.org/abs/2601.08641)
- **Other related papers:**
  - Pump.fun accounted for up to 71.1% of all Solana tokens minted in Q4 2024. — [The Memecoin Phenomenon, arXiv 2512.11850](https://arxiv.org/html/2512.11850v3)
  - Team-level rug-pull-like exits on pump.fun. — [arXiv 2610.41597](https://arxiv.org/pdf/2610.41597)
  - Which early signals predict graduation. — [Predicting success of new tokens: Pump.fun case, arXiv 2602.14860](https://arxiv.org/pdf/2602.14860)
  - Two observation pipelines can see different token sets, which matters for data quality. — [Cross-pipeline coverage, arXiv 2609.18975](https://arxiv.org/pdf/2609.18975)

### Inferences
- The latency race is not winnable for a home or VPS bot on a public or shared RPC. Its realistic niche is a later entry after the first slots, with strict filters, accepting that it buys after the snipers. Backtests must assume the bot is not in slot 0 or block 0.
- "Anti-MEV buy" means different things per chain:
  - Ethereum: Flashbots Protect or a private builder RPC, with revert protection.
  - Solana: a Jito `sendTransaction` with `bundleOnly=true`, or bundles with the tip inside the swap transaction.
  - Base: only "use a trusted RPC". There is no public mempool, but RPC providers can see and sell the flow.
- On Ethereum, the 2023–24 block-0 market was a bribe auction among Telegram-bot users. Paying more than the next bidder was the whole game, and the lower bidders became exit liquidity.

### Gaps
- No independent (non-vendor) measurement was found of Yellowstone gRPC, Helius LaserStream or webhook latency for pump.fun create and migration events. The figures above are vendor claims.
- I did not fetch Helius docs or blog posts (webhooks, LaserStream, Sender), PumpSwap migration docs, or Raydium LaunchLab docs in this session. Verify at https://www.helius.dev/docs and https://www.helius.dev/blog (not verified here).
- I did not fetch Flashbots MEV-Share or bundle docs beyond the Protect overview. See https://docs.flashbots.net/flashbots-mev-share/introduction (linked from the Protect page).
- No primary data was found on "bundled launches", meaning a dev buying with many wallets in the create bundle, beyond the papers above. The full texts of 2607.02795 and 2601.08641 may contain it; I read only the abstracts.

## 2. Safety-check tools, how reliable they are, and how scammers evade them

### Takeaway
GoPlus, Honeypot.is, Token Sniffer and RugCheck mostly check the current contract and pool state, or run one buy/sell simulation. Academic tests show they miss many honeypots. Scammers defeat a snapshot check with delayed or conditional traps, proxy upgrades, hidden or obfuscated mint paths, and fake renounces. Treat these tools as one filter among several, not as a guarantee.

### Cited Findings
- **Bait-and-Trap study (Cernera, La Morgia, Mei, Sassi, Oct 2026):** across 83 Telegram channels and 3,677 events on BSC and ETH, organizers promote honeypot tokens. Organizers profited in 99.3% of cases and extracted over $7M. The authors propose sell-simulation against the live contract state before buying. — [arXiv 2610.10149](https://arxiv.org/abs/2610.10149)
- **Tool comparison in that paper** (per search-result excerpts of the PDF; not verified line by line):
  - Honeypot.is detected 43% fewer honeypots than the authors' tool.
  - GoPlus labeled only 138 tokens as honeypots, against 1,492 found by the authors.
  - Both tools work on the *current state* of the contract and pool, so they can give incomplete results. — [arXiv 2610.10149 PDF](https://arxiv.org/pdf/2610.10149)
- A secondary site cites a 2025 EPJ Data Science study of 17,194 Ethereum tokens with Honeypot.is at 91.6% detection and GoPlus at 81.6%. I could not verify this against the journal. — [openliquid.io](https://openliquid.io/blog/best-rug-pull-detection-tools/)
- RugCheck is Solana-focused. Guides describe its honeypot checking as limited, with no EVM-style buy/sell simulation. These are secondary guides. — [copyfomo checker list](https://www.copyfomo.com/blog/honeypot-token-checker); [geckoscreener](https://www.geckoscreener.com/blog/honeypot-token-checker)
- **Evasion techniques:**
  - **Hidden mint:** devs mint to any address at any time and dump into the pool. In a 2022 BSC case (Pokemoney, NEKO-GOLD) the price fell by nearly 100%.
  - **Obfuscated mint:** mint logic is split across normal-looking functions or modifiers.
  - **Proxy upgrade:** the proxy first points to clean logic, then is upgraded to malicious logic once liquidity builds.
  - **Fake renounce:** a hidden second admin, an upgrade path, or a backdoor modifier keeps control.
  - **Honeypots:** selling is blocked outright, or the sell tax is set prohibitively high. — [Cybersecuritynews analyst guide](https://cybersecuritynews.com/rug-pull-crypto-token-scam-detection/); [arXiv 2608.01609](https://arxiv.org/pdf/2608.01609)
- SoK on rug pulls: one 2022 meme token's backdoor "is not encapsulated by any existing taxonomy nor detectable by current open-source or commercial tools." — [SoK: Rug Pull Causes, Datasets, and Detection Tools, arXiv 2403.16082](https://arxiv.org/pdf/2403.16082)
- Contract-related rug-pull detection research: [CRPWarner, arXiv 2403.01425](https://arxiv.org/pdf/2403.01425)
- Pattern-based scanners work well against copy-paste templates from amateurs. Custom-coded traps evade them. — [ChainAware (vendor)](https://chainaware.ai/blog/best-web3-rug-pull-detection-tools-2026/)
- **Solana-native checks** used by the reference open-source bot:
  - Mint authority renounced.
  - Freeze authority absent.
  - LP burned.
  - Pool-size bounds.
  - Mutable metadata.
  - Socials present.
  - Consecutive filter matches before buying. — [warp-id/solana-trading-bot README](https://github.com/warp-id/solana-trading-bot)

### Inferences
- **For EVM tokens,** a robust contract check combines four things:
  - A fork-simulated buy, transfer and sell. On a local fork, try several block-time offsets and amounts, which helps catch time- or amount-triggered traps.
  - Detection of proxy or upgradeability and of owner-only setters for fee, blacklist or max-tx limits.
  - A check that "renounced" really means no admin roles remain.
  - A re-check at sell time, not only at buy time.
- **For Solana tokens,** the main contract-level risks are mint and freeze authority, Token-2022 extensions (transfer hooks, transfer fees) and LP status. Dev wallet clustering and bundled supply then matter more than contract code. A Bubblemaps-style holder graph is the relevant tool.

### Gaps
- I did not reach the official GoPlus, Honeypot.is, Token Sniffer, De.Fi Scanner, Bubblemaps or SolSniffer docs, or their free API limits, in this session. Known URLs to verify (not checked here):
  - https://docs.gopluslabs.io
  - https://honeypot.is
  - https://tokensniffer.com
  - https://rugcheck.xyz
  - https://de.fi/scanner
  - https://bubblemaps.io
  - https://solsniffer.com
- No study was found that directly measures *delayed* honeypots, which activate after N blocks or after a whitelist ends. The Bait-and-Trap paper only notes the current-state limitation.
- No CertiK, SlowMist or Trail of Bits primary reports were returned by searches.

## 3. Open-source sniper and trading-bot projects, and their malware risk

### Takeaway
There is one well-known, legitimate open-source Solana reference bot (warp-id/solana-trading-bot), plus hundreds of near-identical "sniper bot" repos. Many are forks with spam SEO, and a documented share are malware or key-stealers. The safest learning path is to read reference code and official SDKs (Jupiter, Raydium, pump.fun IDLs) and write the bot yourself. Never run unaudited bot repos with a funded key.

### Cited Findings
- **warp-id/solana-trading-bot** (reference implementation, MS-PL licence, labelled "Beta"):
  - Size and activity: about 2.4k stars, 971 forks, 166 commits.
  - Filters: mint renounced, freezable, LP burned, pool size, mutable metadata, socials, snipe-list.
  - Executors: Jito, or the optional hosted "Warp" executor, which is fee-sharing and claims not to receive the private key.
  - It needs a private key in `.env` and warns against public RPCs for market caching. The README says "for learning purposes".
  - Last commit date was not visible, so maintenance is unverified. — [GitHub](https://github.com/warp-id/solana-trading-bot)
- **Derivative Solana repos** (low trust; mostly forks or SEO repos):
  - **borjamosconi/solana-sniper-trading-mev-bot:** Raydium v4 and pump.fun with Jito/Warp. It credits Filip Dundjer and warp.id. — [GitHub](https://github.com/borjamosconi/solana-sniper-trading-mev-bot)
  - **TauriccResearch/Solana-Trading-Bot:** Raydium CPMM listener, about 47 stars but about 1.3k forks. A fork count far above the star count is a red flag for fork-network inflation. — [GitHub](https://github.com/TauriccResearch/Solana-Trading-Bot)
  - **justFiveDev/Raydium-Sniper-Bot:** CPMM pools via Yellowstone gRPC. — [GitHub](https://github.com/justFiveDev/Raydium-Sniper-Bot)
  - **meodien99/sol-sniper-bot:** Raydium V2 SDK, about 533 days old, likely stale. — [GitHub](https://github.com/meodien99/sol-sniper-bot)
  - **m7md570/solana-raydium-sniper-bot:** 1 commit, 0 stars. — [GitHub](https://github.com/m7md570/solana-raydium-sniper-bot)
  - Many keyword-stuffed repos: [slycompiler/pumpfun-sinperbot](https://github.com/slycompiler/pumpfun-sinperbot), [Frontrunx/solana-pumpfunx-sniper-bot](https://github.com/Frontrunx/solana-pumpfunx-sniper-bot), [bigmovers/solana-freeze-bundler](https://github.com/bigmovers/solana-freeze-bundler), [jahanzaib-codes/solana-pumpfun-sniper-bot](https://github.com/jahanzaib-codes/solana-pumpfun-sniper-bot), [anshuman008/pumpfun-grpc-sniper](https://github.com/anshuman008/pumpfun-grpc-sniper). None was audited here. Treat all as untrusted. Some, like "freeze-bundler", openly describe scam-launch tooling.
- **Malware evidence:**
  - **scam-bot-watch** is a volunteer GitHub list of fake Solana sniper, pump.fun, MEV, copy-trade, Polymarket and Hyperliquid bot repos, with findings up to 2026-09-27.
    - Red flags: asks for a private key or seed, "run setup.exe" or a zip, disable antivirus, hex or base64 hidden endpoints, large .zip or .pkg archives, sudden stars from new accounts, guaranteed profit.
    - Confirmed techniques: a reversed-hex hidden domain, in-memory Windows payload loading, a 14 MB bundled archive, byte-identical loaders across repos, fake stars. — [dunksmaster/scam-bot-watch](https://github.com/dunksmaster/scam-bot-watch)
  - **RedLine Stealer (2023):** password-protected "Uniswap/PancakeSwap sniper bot" archives on GitHub delivered RedLine, with a network of forks used to fake a community. — [Martin Spielmann analysis](https://martinspielmann.de/2023-03-03-kadenio-uniswap-pancakeswap-sniper-bot/)
  - **Hijacked GitHub org (StepSecurity):** a malicious Polymarket bot in a hijacked dev-protocol org used typosquatted npm dependencies to steal wallet keys and could open an SSH backdoor. — [StepSecurity](https://www.stepsecurity.io/blog/malicious-polymarket-bot-hides-in-hijacked-dev-protocol-github-org-and-steals-wallet-keys)
  - Check Point's "Stargazers Ghost Network" spread malware through coordinated GitHub accounts. This comes via secondary coverage. — [IBM community blog](https://community.ibm.com/community/user/blogs/sua-kim/2024/09/13/github-malware-3000)
  - A sniper-bot repo had an issue reporting its key material in a leaked dataset. — [ShopkeeperString/crypto-sniper-bot issue #1](https://github.com/ShopkeeperString/crypto-sniper-bot/issues/1)
- Paid Ethereum bots (Banana Gun, Maestro) and their fee tables appear mostly in vendor or competitor comparisons. One lists Maestro at 1.0% and Banana at 0.5–1.0%. — [mevdao (competitor)](https://mevdao.org/blog/banana-gun-vs-maestro-vs-mev-dao-eth-sniping-compared); [Gate top-10 meme bots](https://www.gate.com/learn/articles/top-10-meme-trading-bots/5195)
- Telegram-bot custody risk: the Banana Gun analysis documents how bot operators can capture value from users' bribes through builder routing. — [Gate Learn](https://www.gate.com/learn/articles/how-the-banana-gun-siphoned-millions-of-dollars-from-users-and-ethereum-validators/3815)

### Inferences
- **Practical rules for this project:**
  - Use only a burner wallet holding the minimum funds.
  - Never paste a main seed.
  - Pin and review every dependency, and look for postinstall scripts and obfuscated strings.
  - Prefer official SDKs over "bot" repos.
  - Treat any repo that ships binaries or archives, or whose forks far outnumber its stars, as hostile.
- For paper trading, running any third-party bot code is unnecessary. The user's own detector plus a simulator is safer and teaches more.

### Gaps
- I did not verify current maintenance or activity for Freqtrade, Hummingbot or the Jupiter API in this session. Known URLs to check (not verified here):
  - https://github.com/freqtrade/freqtrade (CEX-focused, strong backtesting, not a DEX sniper)
  - https://github.com/hummingbot/hummingbot (market-making/connectors, including Gateway for DEXs)
  - https://dev.jup.ag (Jupiter swap/quote API)
- No EVM open-source sniper repo was vetted here. EVM learning would rely on Flashbots example code (https://github.com/flashbots, not fetched) and Uniswap v2/v3 SDK docs.

## 4. Data APIs for new pairs, and their free limits

### Takeaway
For paper trading at "new pair" granularity, DexScreener (no key) and GeckoTerminal (new pools endpoint) are the easiest free starts. For Solana launches with low latency you need a raw RPC or stream source: Helius websockets/webhooks or a Yellowstone gRPC provider. Bitquery and Codex suit historical trade reconstruction but are paid or trial-only. Published free limits conflict, so check the official docs.

### Cited Findings
- **DexScreener:** no API key is required. Secondary sources report about 300 req/min for pair and token endpoints and 60/min for profile endpoints, with no paid tier to raise limits. It is good for spotting new pairs across chains but lacks candles and trade history. — [coinpaprika comparison](https://coinpaprika.com/education/best-free-dex-api-2025-dexpaprika-vs-dextools-vs-geckoterminal-vs-dexscreener-vs-birdeye/); [cryptowalletbasics](https://www.cryptowalletbasics.com/dexscreener-api-alternatives/)
- **GeckoTerminal:** reported limits conflict. One source says about 10 calls/min without a key and 100/min with a free CoinGecko Demo key. Another says 30 calls/min and 1,800/hour. It has strong chain coverage and a new-pools endpoint. — [coinpaprika](https://coinpaprika.com/education/best-free-dex-api-2025-dexpaprika-vs-dextools-vs-geckoterminal-vs-dexscreener-vs-birdeye/); [freecryptoapis directory](https://freecryptoapis.com/)
- Codex (a vendor) published a piece on designing around GeckoTerminal uptime risks. — [Codex blog](https://www.codex.io/blog/crosschain-price-feed-uptime-designing-around-geckoterminal-api-risks-and-buildi)
- **Birdeye:** reported free tiers conflict (30,000 compute units at 1 rps, against 15 rps on entry plans). Paid plans run about $39–$499/month. — [madeonsol comparison](https://madeonsol.com/compare-data-apis); [coinpaprika](https://coinpaprika.com/education/best-free-dex-api-2025-dexpaprika-vs-dextools-vs-geckoterminal-vs-dexscreener-vs-birdeye/)
- **Bitquery:**
  - Pricing: there is no standing free plan, only a trial of about 1,000 points. Paid plans are reported at 30, 90 or 240 req/min. — [coinpaprika](https://coinpaprika.com/education/best-free-dex-api-2025-dexpaprika-vs-dextools-vs-geckoterminal-vs-dexscreener-vs-birdeye/)
  - Coverage: Solana pairs, trades, OHLC and live streams, including DEXScreener-style queries. — [Bitquery docs](https://docs.bitquery.io/docs/blockchain/Solana/DEXScreener/solana_dexscreener/)
- **Helius:** the free tier is reported as 1M credits/month, about 10 RPC req/s and 2 DAS req/s. Websockets are cited as fast for new-pool detection. This is a secondary source. — [madeonsol](https://madeonsol.com/compare-data-apis); [coinpaprika](https://coinpaprika.com/education/best-free-dex-api-2025-dexpaprika-vs-dextools-vs-geckoterminal-vs-dexscreener-vs-birdeye/)
- Dedicated filtered Yellowstone gRPC providers exist (for example Subglow), all paid. — [Subglow](https://subglow.io/grpc)
- Data coverage itself differs between observation pipelines on pump.fun. This is a backtest-data caveat. — [arXiv 2609.18975](https://arxiv.org/pdf/2609.18975)

### Inferences
- **Suggested stack for paper trading:**
  - Detection: Helius free websockets/logs or `PairCreated` event subscriptions on an EVM RPC.
  - Enrichment: DexScreener or GeckoTerminal.
  - Historical replay: Bitquery or Dune.
  - Cross-check: compare two sources, because pipelines miss different tokens.

### Gaps
- I did not fetch official Moralis, Codex, Birdeye, Helius or DexScreener pricing pages, so all numeric limits above are secondary and conflicting. Official URLs to verify (not checked here):
  - https://docs.dexscreener.com
  - https://apiguide.geckoterminal.com
  - https://docs.birdeye.so
  - https://docs.moralis.com
  - https://www.helius.dev/pricing
  - https://docs.codex.io

## 5. Educational resources: docs, research and courses

### Takeaway
The core reading list is:
- **Official docs:** Jito low-latency send, Flashbots Protect and MEV-Share, Base transaction ordering.
- **Course:** the Berkeley RDI DeFi MOOC, which has MEV and PBS lectures.
- **Memecoin preprints from 2026:** the pump.fun measurement and rug/honeypot papers listed above.

Paradigm, Stanford and MIT course material was not verified in this session.

### Cited Findings
- **Berkeley RDI DeFi course** (Christine Parlour, Dawn Song) has offerings for S21, F22, F23, F24 and F25. It includes an MEV, auctions and proposer-builder-separation lecture by Fan Zhang (Yale) in F24 and student projects measuring MEV. — [Berkeley DeFi F24](https://rdi.berkeley.edu/berkeley-defi/f24); [F25](https://rdi.berkeley.edu/berkeley-defi/f25); [Fan Zhang lecture slides](https://rdi.berkeley.edu/berkeley-defi/assets/material/f24/lec8-fan-zhang.pdf); [S21](https://rdi.berkeley.edu/berkeley-defi/s21)
- Lehar and Parlour, "Battle of the Bots", on flash loans and MEV. It is a preliminary working paper. — [AEA 2023 program](https://www.aeaweb.org/conference/2023/program/paper/NSykhQtQ)
- Ethereum.org MEV developer docs. — [ethereum.org MEV](https://ethereum.org/am/developers/docs/mev)
- **Official docs:**
  - [Jito low-latency transaction send](https://docs.jito.wtf/lowlatencytxnsend/)
  - [Flashbots Protect](https://docs.flashbots.net/flashbots-protect/overview), with sections on MEV-Share, MEV-Boost and builders
  - [Base transaction ordering](https://docs.base.org/base-chain/network-information/transaction-ordering)
  - [Base Flashblocks FAQ](https://docs.base.org/base-chain/flashblocks/faq)
- **Practitioner writing:**
  - BowTiedDevil, "Degen Code", on Flashblocks on Base mainnet. — [Degen Code](https://www.degencode.com/p/flashblocks-on-base-mainnet)
  - A Flashblocks critique (opinion). — [Substack](https://sheys.substack.com/p/the-truth-about-flashblocks-on-base)
- **Academic reading list (memecoins and launches):**
  - [2610.39458](https://arxiv.org/abs/2610.39458) (early buyers)
  - [2607.02795](https://arxiv.org/pdf/2607.02795) (sniper cohorts)
  - [2610.41597](https://arxiv.org/pdf/2610.41597) (serial rugs)
  - [2601.08641](https://arxiv.org/abs/2601.08641) (copy-trading bots)
  - [2512.11850](https://arxiv.org/html/2512.11850v3) (memecoin phenomenon)
  - [2602.14860](https://arxiv.org/pdf/2602.14860) (predicting pump.fun success)
  - [2610.10149](https://arxiv.org/abs/2610.10149) (Telegram honeypots)
  - [2610.03922](https://arxiv.org/html/2610.03922) (Base Flashblocks PGAs)
  - [2403.16082](https://arxiv.org/pdf/2403.16082) (rug-pull SoK)
  - Several 2026 IDs, especially 2607.02795, carry correction notices. Re-check versions before citing numbers.

### Inferences
- The best sequence for this user:
  1. Jito and Solana transaction docs, then Flashbots Protect and MEV-Share, then Base ordering. This explains *execution*.
  2. The pump.fun measurement papers. These explain *who you trade against*.
  3. The honeypot and rug-pull papers. These explain *what the filters must catch*.
  4. Berkeley MOOC MEV lectures for theory.

### Gaps
- Not verified in this session; check before recommending:
  - Paradigm research posts on MEV and AMMs: https://www.paradigm.xyz/writing
  - Flashbots research and writings: https://writings.flashbots.net
  - Stanford CS251: https://cs251.stanford.edu
  - MIT blockchain/DCI course pages
  - Helius blog
  - Books: for example "Mastering Ethereum" (Antonopoulos and Wood), and "How to DeFi" (CoinGecko)

## 6. How to backtest or paper-trade a sniper strategy realistically

### Takeaway
Most "profitable" sniper backtests are artifacts: they assume fills at the first trade price, which a retail bot never gets. A realistic simulator must model:
- your actual inclusion position (slot or block offset relative to the snipers)
- the AMM or bonding-curve price impact of the trade itself and of the trades ahead of it in the same block
- all fees and tips
- failed or reverted transactions that still cost fees
- sell-side failures (honeypots, taxes, freezes)
- survivorship and coverage bias in the data

### Cited Findings
- Out-of-sample, entering at the earliest *visible* group signal lost money in all 32 tested configurations and was no better than random entry. The author warns that some evaluation errors can make the same data look profitable. — [arXiv 2610.39458](https://arxiv.org/abs/2610.39458)
- The copy-trading paper reports about 3% average return per coin only "under realistic market frictions". This shows the gap between frictionless and realistic evaluation. — [arXiv 2601.08641](https://arxiv.org/abs/2601.08641)
- **Execution cost and failure facts to model:**
  - Solana: Jito tips start at a 1000-lamport minimum but must win an auction under load. A returned bundle ID does not mean it landed. Non-bundle sends skip preflight, so failed transactions still pay fees. — [Jito docs](https://docs.jito.wtf/lowlatencytxnsend/)
  - Ethereum: Flashbots Protect's revert protection avoids paying gas on failure. — [Flashbots Protect docs](https://docs.flashbots.net/flashbots-protect/overview)
  - Base: a transaction arriving after the 200 ms block snapshot waits for the next block, whatever its fee. Transactions inside a block are fee-ordered. — [Base docs](https://docs.base.org/base-chain/network-information/transaction-ordering)
  - Base same-block snipers paid over $44k in priority fees on a single launch, which sets the fee level a competitive bot faces. — [CoinDesk](https://www.coindesk.com/business/2025/11/21/snipers-made-usd1-3m-on-jesse-pollak-s-creator-coin-debut-on-base)
- On Ethereum block 0, fill priority is set by bribe size, and lower bribers become exit liquidity. A paper trader must therefore assume a fill position based on the bribe it would actually pay. — [Gate Learn reprint](https://www.gate.com/learn/articles/how-the-banana-gun-siphoned-millions-of-dollars-from-users-and-ethereum-validators/3815)
- Different data pipelines see different token sets on pump.fun, a source of selection bias. — [arXiv 2609.18975](https://arxiv.org/pdf/2609.18975)
- Honeypots that pass at buy time but fail at sell time are common in some channels: organizers profited in 99.3% of Bait-and-Trap events. A paper trader must simulate the *sell* at exit time, not assume it succeeds. — [arXiv 2610.10149](https://arxiv.org/abs/2610.10149)

### Inferences
- **Recommended paper-trading design:**
  1. Record every detected launch, including the ones you reject, to avoid survivorship bias.
  2. Set the simulated entry as the first trade at or after `detect_time + your measured latency + one block or slot`, never the creation price.
  3. Apply the constant-product formula (`x*y=k`, with fee) or the pump.fun bonding curve to compute the fill after all earlier same-block trades.
  4. Add priority fee, tip, protocol fee and bot fee. Draw a failed-transaction probability, with its fee cost, from your own live dry-run sends.
  5. At exit, re-run a sell simulation or honeypot check. Model the trailing stop with the same latency and price impact, and use the pool's *current* reserves, not the chart price.
  6. Report results net of costs, with walk-forward or hold-out evaluation, against a random-entry baseline. This is the 2610.39458 method.
- Measure your own latency empirically: log your detection timestamp against the on-chain slot or block of the creation transaction, and against the first 10 buyers' slots. That tells you which slice of the order flow you can realistically reach.

### Gaps
- No open-source, validated "sniper backtester" with AMM-impact and MEV modelling was found in this session.
- No Paradigm or Flashbots primary write-up on Uniswap v2 price impact for backtesting was retrieved. The constant-product math is standard (Uniswap v2 whitepaper, https://docs.uniswap.org; not fetched here).

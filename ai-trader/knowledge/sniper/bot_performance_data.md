# Memecoin sniper bots and Telegram trading bots: what the data shows about performance

Context: a TikTok clip shows a "Night Sniper" bot "on Banana Gun" (Ethereum fresh pairs) turning $147 into $1,785 (about 12x). These notes collect documented data on how such bots work commercially and how their users and memecoin traders actually perform. Current date is December 2026. Data from 2023 is flagged as older.

Source-quality note: many volume, revenue and user figures come from Dune dashboards (whale_hunter, adam_tehc) and DefiLlama, as quoted by Substack and news aggregators. I could not open the dashboards directly. Treat the figures as approximate snapshots. Where sources conflict, both are given.

---

## 1. Major bots and platforms: fees, volume, users, revenue

### Takeaway
Telegram bots and web "trading terminals" are fee businesses. They charge about 0.75–1.5% of every trade, whether the trade wins or loses. Several have earned $50M–$440M+ in cumulative fees. Between 2025 and 2026 the market moved from Telegram bots (Maestro, Banana Gun, Trojan, BonkBot, Unibot) to web terminals, with Axiom holding about 70% of Solana terminal share in 2026. Banana Gun, the bot named in the video, has earned about $86M in cumulative revenue. Its current daily volume is small (about $1M/day in a mid-2026 snapshot).

### Cited Findings
**Cumulative metrics (mid-2026 snapshot, "State of the Trenches H1'26", based on Dune and DefiLlama charts)** — [The Learning Pill, H1'26](https://thelearningpill.substack.com/p/the-state-of-the-trenches-h126)

| Platform | Cumulative revenue | Lifetime volume | Users / trades | Recent daily activity |
|---|---|---|---|---|
| Photon | >$440M | >$45B (text) | n/a | ~$954K volume, ~$11K fees/day |
| Trojan | >$223.5M | $28.7B | 2.79M users, 199M trades | ~$2.5M volume, 55K trades/day |
| BullX | >$203M | $25.2B | 2.4M users | (trading later paused, see below) |
| Axiom | passed $200M in 202 days | $20.5B | n/a | n/a |
| Maestro | $140M | n/a | 705K users | ~$1.7M volume, ~$10.6K fees/day |
| GMGN | ~$137M | n/a | n/a | n/a |
| BonkBot | $93.9M | $14.9B | 549K users, 99M trades | ~1K DAU |
| **Banana Gun** | **$86M** | **$16.3B** | **>1.5M users, 26.6M trades** | **~$1M volume, 10K trades, 5.3K DAU** |
| Bloom | $61M (June 2026) | n/a | n/a | n/a |
| Sol Trading Bot | $53M | $5.2B | >1.6M users, 36M trades | n/a |
| Terminal (Padre) | n/a | $2.7B | >252K users, 37M trades | n/a |
| Unibot | $7.43M | >$1.18B | 47.5K users, 1.7M trades | n/a |

Caveats on this table: the article attributes some figures loosely. For example, its GMGN and Photon "cumulative DEX volume" figures ($243M and $65M) contradict their revenue figures. An aggregator summary also notes that the $140M revenue figure for Maestro may be confused with Trojan's in some write-ups. Source: [aggregated search summary of the same article](https://thelearningpill.substack.com/p/the-state-of-the-trenches-h126).

**Market share shifts**
- Solana terminal share (Dune, adam_tehc, 2026): Axiom 70%, Terminal (Padre) 12.5%, GMGN 11.1%, Photon 1.9%, Bloom 1.3%, Maestro 1%. Axiom rose from 4.41% (Feb 2025) to 57.33% (July 2025) to over 70% (2026). Photon fell from more than 30% (Jan 2025) to under 10% within six months. — [The Learning Pill](https://thelearningpill.substack.com/p/the-state-of-the-trenches-h126)
- Peak monthly fees (2025): Photon about $84.6M in January 2025, BullX about $54.6M in one month, Axiom about $92.7M in May 2025 (third-party compilations of DefiLlama data). — [MemeTools comparison](https://memetools.io/news/solana-trading-terminals-compared); [Basis Point](https://basispointres.substack.com/p/the-fall-of-protocol-owned-frontends)
- Late-2026 DefiLlama 30-day fees (as summarized): Axiom about $34.6M, GMGN about $4.36M, Photon about $0.69M. — [Toekn fee guide](https://www.toekn.com/guides/fees) / [OpenChainBench](https://openchainbench.com/benchmarks/trading-platform-wars) (secondary summary; verify on DefiLlama)
- BullX has stopped trading, with no relaunch date published. — [Terminalpedia](https://terminalpedia.com/compare/bullx-alternatives)

**Live 24h snapshot, 21 Dec 2026 (OpenChainBench, tehcscreener/Allium data)** — [OpenChainBench #201](https://openchainbench.com/benchmarks/trading-platform-wars)
- pump.fun front-end $25.26M volume and $61.6K fees (0.32% take rate). Axiom $21.97M and $185.1K (0.88%). Fomo $20.91M and $95.8K (0.46%). GMGN $11.32M and $119K (1.05%). Terminal (Padre) $6.68M and $67.3K (1.01%). Trojan $535.7K and $6.65K (1.24%). Photon $193.9K and $1.98K (1.02%).
- Measured take rates across terminals range from 0.39% to 2.2%. Trojan advertises 0.9%, but the data reads 1.12–1.24%.
- Total tracked terminal volume is only about $87M/day, a small fraction of the 2024–early 2025 peak.

**Fees (advertised)**
- Fees across Axiom, Photon, BullX NEO, GMGN, Trojan, BONKbot and Bloom have converged around 1% per trade. In 2025, Axiom was 0.8% (0.7% with a referral) and GMGN was up to 1.5%. Photon was about 2% in early 2025 guides. — [Toekn fee guide](https://www.toekn.com/guides/fees); [Medium comparison](https://medium.com/@moiofficial/axiom-trade-vs-gmgn-vs-bullx-neo-vs-photon-sol-solana-trading-platforms-c61b84547873)
- Banana Gun: about 1% on snipes and 0.5% on manual trades, according to third-party guides. I did not verify this against Banana Gun's own docs. — [CoinGecko Telegram bot guide](https://www.coingecko.com/learn/top-telegram-trading-bots)
- Banana Gun's self-reported weekly recap (4–10 Aug 2025) claims $220.94M weekly volume, against $112.92M for Trojan and $87.95M for Maestro. This is self-reported marketing by an interested party. — [Banana Gun blog](https://blog.bananagun.io/blog/banana-gun-weekly-recap-august-4-10-2025)

**Launchpad context (pump.fun)**
- From Mar 2024 to 23 Oct 2026, pump.fun traders paid about $2.34B in fees on about $394B of trading. Pump.fun kept about $1.37B and spent $456M buying back PUMP (CMZ tally of DefiLlama data). — [CryptoMediaZone](https://cryptomediazone.com/meme-coin-hall/pump-fun-who-made-money/)

### Inferences
- The bot business model is "toll booth" economics. Revenue scales with user trading volume, not user profits. A bot earning $86M–$440M in fees means its users collectively paid that amount, whatever their PnL.
- At 1% per side, a round-trip snipe (buy and sell) costs about 2% in bot fees alone, before priority/Jito tips, DEX fees and slippage. A strategy of many small snipes has to clear that cost barrier on every trade.
- Banana Gun's mid-2026 snapshot (about $1M/day volume, about 5.3K DAU) shows that Ethereum "fresh pair" sniping is now a niche. The claim in the video cannot be checked against any public per-strategy data.

### Gaps
- I could not open the Dune dashboards or DefiLlama pages directly (blocked or rendered only in charts). Figures are as quoted by secondary sources.
- No source gives revenue per active user, or what share of a bot's users are net profitable. Bots do not publish user PnL distributions.
- No Messari, The Block or Blockworks full-text research report on Telegram bots was retrieved in this pass.

---

## 2. What share of pump.fun and memecoin traders are profitable? Graduation and token survival

### Takeaway
For most of 2024–2025, fewer than half of pump.fun wallets had positive realized PnL, with a low of 30.1% in June 2025. As of January 2025, only about 0.41% of 13.5M wallets had made $10K or more. A 2026 rebound to 73% "profitable" wallets is mostly tiny gains ($1–$500), and it excludes unsold losing bags. Under 1% of pump.fun tokens ever "graduate" (in mid-2026 the rate was about 0.2–0.26%), and Solidus Labs flagged 98.6% of pump.fun tokens as pump-and-dumps or rug pulls.

### Cited Findings
**Profitability**
- January 2025, Adam Tehc's Dune dashboard: about 0.41% (about 55,000) of about 13.5M pump.fun wallets had realized profits of $10,000 or more. About 293–294 wallets had made over $1M. About 5 per 10,000 wallets had made over $100K. Pump.fun co-founder Alon Cohen disputed the methodology: about 30% of wallets had only one sell, and post-graduation profits are excluded. — [CryptoMediaZone](https://cryptomediazone.com/meme-coin-hall/pump-fun-who-made-money/)
- CoinGecko/Dune (published around May 2026): 73.3% of active pump.fun wallets had positive realized PnL in April 2026, a record. The monthly path was 50.08% (Jan 2026), 56.83% (Feb), 70.00% (Mar) and 73.28% (Apr). From April 2024 to late 2025 the share rarely exceeded 50%, with a low of 30.1% in June 2025. — [Bitget news, citing CoinGecko](https://www.bitget.com/news/detail/12560605404343); [CryptoAdventure](https://cryptoadventure.com/pump-fun-traders-flip-profitable-as-memecoin-market-narrows/); [CoinGecko Research (original, 403 when fetched)](https://www.coingecko.com/research/publications/pump-fun-traders-are-making-a-comeback)
- April 2026 distribution: 65.1% of wallets made $1–$500, 25.2% lost $1–$500, and only 5.4% made more than $1,000. — [CoinInsider](https://www.coininsider.com/news/pump-fun-hits-two-year-high-as-73-of-traders-turn-profitable-in-april-2026); [CoinDirection](https://www.coindirection.com/news/pumpfun-sees-trader-turnaround-2026-reports-coingecko-data)
- Methodology caveats: the data covers realized PnL only and excludes wallets still holding unsold tokens. Wallet counts cannot separate humans from bots, and one trader can run hundreds of wallets. — [CryptoAdventure](https://cryptoadventure.com/pump-fun-traders-flip-profitable-as-memecoin-market-narrows/); [CryptoMediaZone](https://cryptomediazone.com/meme-coin-hall/pump-fun-who-made-money/)
- Class-action plaintiffs against pump.fun estimate retail losses of $4B–$5.5B. This is a litigation estimate, not a finding. The suit cites a 27 Apr 2024 team-chat message from Cohen containing "even though most lose". — [CryptoMediaZone](https://cryptomediazone.com/meme-coin-hall/pump-fun-who-made-money/)

**Token fraud and survival**
- Solidus Labs (published 7–8 May 2025; covers Jan 2024–Mar 2025): 98.6% of more than 7M pump.fun tokens showed pump-and-dump or rug-pull characteristics. Only about 97,000 kept at least $1,000 in liquidity. On Raydium, about 93% of pools (about 361K) showed soft-rug characteristics, with a median rug of about $2,832 and a largest of about $1.9M. Solidus's own page says 98.7%. Pump.fun publicly disputed the report. — [Solidus Labs report](https://www.soliduslabs.com/reports/solana-rug-pulls-pump-dumps-crypto-compliance); [CoinDesk](https://hotfix.coindesk.com/business/2025/05/07/98-of-tokens-on-pump-fun-have-been-rug-pulls-or-an-act-of-fraud-new-report-says); [BeInCrypto](https://beincrypto.com/pump-fun-tokens-scams-solidus-labs-report/)
- Chainalysis: 74,037 tokens launched in 2024 (3.59% of launches) were flagged as suspected pump-and-dumps. I took this from a secondary citation and did not verify it against the Chainalysis publication. — [Walbi blog](https://walbi.com/blog/meme-coin-ai-trading-bots)

**Graduation rates (share of tokens completing the bonding curve and migrating to a DEX)**
- All-time rate about 1.4% (Dune). — [Solana Compass](https://solanacompass.com/news/pumpfun-launched-42000-tokens-in-one-day-fewer-than-2-will-ever-reach-a-dex)
- 2024 peak week: 1.67% (November 2024, Dune). — [Cointelegraph](https://cointelegraph.com/news/pump-fun-memecoins-are-dying-at-record-rates-less-than-1-survive)
- Week of 9–15 March 2026: 2.01%, the highest since July 2025. — [KuCoin flash](https://www.kucoin.com/news/flash/pump-fun-meme-coin-graduation-rate-hits-2-01-highest-since-july-2025)
- Mid-June 2026: about 0.26% (Dune), roughly 2–3 graduates per 1,000 launches. — [DEXTools](https://www.dextools.io/news/pump-fun-graduation-collapse-solana-fees-2026)
- arXiv preprint (July 2026), covering 832,941 launches from 8 May to 10 June 2026: pooled graduation rate 0.198% (95% CI 0.189–0.208%), down from 0.63% in Sep–Oct 2025. — [arXiv 2607.02823](https://arxiv.org/abs/2607.02823)
- Late July 2026: a spike to 6.7% on one day after the BOOST launch-mechanism change. The Block notes caveats about the mechanism. — [The Block](https://theblock.co/news/defi/2026-07-29-pump-fun-token-graduation-rate-jumps-boost-changes-launch-incentives-409815)
- H1 2026: "under 1% of launched tokens are graduating" (Dune, adam_tehc). — [The Learning Pill](https://thelearningpill.substack.com/p/the-state-of-the-trenches-h126)
- Pump.fun activity fell about 80% in three months in 2026, as traders rotated into perps. — [The Block](https://www.theblock.co/post/404806)

### Inferences
- The "73% profitable" 2026 figure does not support the TikTok narrative. Most winners made under $500. Holders of unsold tokens are excluded, and wallet-level stats overcount bots and multi-wallet operators.
- With a graduation rate of 0.2–2%, roughly 98–99.8% of new tokens a sniper buys never reach a DEX. A sniper strategy is profitable only if the winners outweigh a very high loss rate plus fees.

### Gaps
- No dataset found that separates the PnL of bot users (Banana Gun, Maestro and others) from manual traders.
- No reliable median token lifespan was found in this pass. Solidus's liquidity threshold is the closest proxy.
- Ethereum-specific "fresh pair" profitability data (the video's setting) was not found. Most 2024–2026 research focuses on Solana and pump.fun.

---

## 3. Sniping specifically: bot share at launch, sniper PnL, bundles, insider and developer sniping

### Takeaway
Sniping is pervasive. Outside wallets buy in the first block of 24–38% of pump.fun launches, and sniper bots are present in 28% to 84% of launches, depending on the definition. But the money mostly goes to insiders. Bitquery estimated that developers and bundled wallets made at least $579M net from launches up to June 2026, against about $31.5M for sniper bots. Retail sniper bots are therefore mostly competing against developer-controlled "bundle" wallets that buy in the same block. Academic work finds that sniper presence has a negligible effect on token performance, while launch bundles are linked to faster dumps.

### Cited Findings
- Bitquery investigation (about 8.2M pump.fun launches, 30 Oct 2025 to 7 Oct 2026): outside wallets bought in the first trading block in 38% of launches. Sniper bots were flagged in 28% of launches and suspected developer-linked wallets in 21%. — [KuCoin flash](https://www.kucoin.com/news/flash/pump-fun-to-impose-block0-fee-on-memecoin-launch-snipe-trades-from-dec-4)
- Bitquery: developers and wallets engaged in bundling kept at least $579M net of fees from sold positions (launches up to June 2026), compared with about $31.5M earned by sniper bots. Secondary coverage gives inconsistent date ranges. A Korean report (TokenPost) gives different framings: a $752.5M tracker total, of which $193.9M was trading profit across 3,170 cases (Oct 2025–Aug 2026). — [CoinStats/Cryptonomist](https://coinstats.app/news/e65c9b320b047c3b6a5aaf3031eabc31602e28f39b33734cde6767cf9cf0aa97_Pumpfuns-antisniping-fee-coincides-with-41-less-launchblock-spending/); [TokenPost](https://www.tokenpost.kr/news/cryptocurrency/427196)
- Pump.fun introduced a 1% "Block0 Fee" from 4 December 2026, charged on top of the 1.25% bonding-curve fee on non-creator buys and sells in the creation block. In the first week, non-creator launch-block spending fell 41% (354,942 to 209,383 SOL), and the share of launches with outside block-0 buys fell from 24.55% to 17.29%. Buying in blocks 1–10 rose from 4.42% to 4.73% of bonding-curve buying, suggesting bundling and sniping shifted to block 1. Fees collected: 2,129.54 SOL from 147,479 trades. (Pumpdata data via Cryptonomist, 17 Dec 2026.) — [CoinStats/Cryptonomist](https://coinstats.app/news/e65c9b320b047c3b6a5aaf3031eabc31602e28f39b33734cde6767cf9cf0aa97_Pumpfuns-antisniping-fee-coincides-with-41-less-launchblock-spending/)
- Bitquery: as Solana block times shortened, the share of pump.fun coins receiving an outside buy in their first block fell from 42% to 32%. Within about 1.3 seconds of launch, the shares were roughly 53% and 52%, so faster blocks did not stop sniping. — [CryptoNews.net](https://cryptonews.net/news/finance/33655703/); [AsiaTokenFund](https://asiatokenfund.com/faster-solana-slots-fail-to-stop-memecoin-bot-snipers/)
- arXiv 2601.08641 (Jan 2026; the first 1,000 pump.fun coins to migrate after the $TRUMP launch on 17 Jan 2025, Flipside data): "most projects" have sniper bots. Performance differences with and without sniper bots are negligible. Launch bundles (creator-funded wallets buying in the creation block) are linked to shorter dump durations. Separate paper summaries report bundles in about a quarter of projects. Most retail traders in the MAO case study closed at a loss. — [arXiv 2601.08641](https://arxiv.org/html/2601.08641v1)
- A separate study of pump.fun-style launches reports sniper bots (buys within the first 5 blocks) in 84% of projects, plus creator-controlled "rat bots" in the creation block. — [Sydney Banking & Financial Conference 2025 paper](https://sbfc.sydney.edu.au/2025/papers/SBFC2025_4G3_P154.pdf) (as summarized in search; full text not read)
- Older (2023), Ethereum/BSC: "Ready, Aim, Snipe!" (Cernera et al., WWW 2023; expanded in ACM TOIT, Aug 2025). It identified addresses that repeatedly profit from sniping. Sniping on Ethereum has a higher success rate but needs larger capital. Exact profit figures were not retrieved. — [researchr: Blockchain Warfare (TOIT 2025)](https://researchr.org/publication/CerneraMMMS25); [AMiner abstract](https://www.aminer.cn/pub/64635375d68f896efabc3189/ready-aim-snipe-analysis-of-sniper-bots-and-their-impact-on-the)
- Additional 2026 studies, read by title only: serial rug-pull-like exits by teams on pump.fun ([arXiv 2610.41597](https://arxiv.org/pdf/2610.41597)), early-buyer groups and fast-wallet teams ([arXiv 2610.39458](https://arxiv.org/abs/2610.39458), F. Gafarov, Oct 2026; full text not extracted), and the MemeTrans dataset of 41K+ launches using bundled-account traces ([arXiv 2602.13480](https://arxiv.org/html/2602.13480v1)).

### Inferences
- The order of magnitude, roughly $579M to insiders against $31.5M to snipers (at least 18:1), suggests the most profitable "sniping" is done by the token creators themselves. Retail sniper-bot users are often the counterparties buying into supply that developers bundled.
- Total sniper profit of about $31.5M across millions of launches and many competing bots implies a low expected profit per retail sniper, before the bot's own fees (about 1% per side).
- A clip showing one 12x trade is consistent with a strategy with heavy-tailed returns and negative expected value. Without the full trade log, one winning trade says nothing about overall profitability.

### Gaps
- Bitquery's original investigation page could not be accessed. Figures come from secondary coverage with inconsistent date ranges.
- No measured data on how often snipers get rugged (share of sniped tokens that rug before the sniper exits).
- No PnL breakdown by bot brand (for example, Banana Gun snipers versus others).

---

## 4. Security incidents of these bots

### Takeaway
Custodial or semi-custodial Telegram bots have repeatedly been exploited. Users lost funds in incidents at Maestro (Oct 2023), Unibot (Oct 2023), and Banana Gun (Sept 2024, plus a botched token launch in Sept 2023). The common risks are router contracts holding unlimited token approvals, and bot-held private keys. Some teams refunded users, but the pattern shows these bots carry custody risk on top of trading risk.

### Cited Findings
- **Banana Gun, 19 September 2024:** about $3M (initially reported as $1.9M; Cryptonews headline: about 500 ETH) drained from 11 users (initially reported as 36), mostly experienced, well-known traders. Banana Gun attributed it to a "potential vulnerability in the Telegram message oracle". The attacker manually transferred ETH out of victims' wallets. Both the Ethereum and Solana bots were shut down. Banana Gun promised full refunds from its treasury, and rekt.news criticized security measures (2FA, transfer delays) as having arrived late. — [rekt.news](https://rekt.news/bananagun-rekt); [The Block](https://www.theblock.co/news/ecosystems/2024-09-25-banana-gun-exploit-refund-318074); [Cryptonews](https://cryptonews.com/news/telegram-bot-banana-gun-users-lose-500-eth-to-hack-whats-going-on/)
- **Banana Gun BANANA token, 11–12 September 2023 (older):** a tax-logic bug in the token contract, which had passed two audits, crashed BANANA more than 99% within about 3 hours of launch, from about $8.70 to about $0.02. The team relaunched with an airdrop to compensate holders. — [Cointelegraph](https://cointelegraph.com/news/banana-gun-failed-contract-passed-audits-but-chat-gpt-found-the-bug-in-seconds)
- **Maestro, 24 October 2023 (older):** a router contract vulnerability let an attacker steal tokens users had pre-approved to the router. Losses were about $500K (rekt.news cites a $200K figure). Maestro compensated affected users. — [CertiK](https://www.certik.com/blog/maestro-and-unibot); [rekt.news](https://rekt.news/bananagun-rekt)
- **Unibot, 31 October 2023 (older):** the same class of approval/router flaw, with more than $560K–$600K drained from users. The UNIBOT token fell about 40%, and Unibot paused its new router. — [Cointelegraph](https://cointelegraph.com/news/unibot-contract-560-k-exploit-crashes-token-price-40); [rekt.news](https://www.rekt.news/unibot-rekt); [CertiK](https://www.certik.com/blog/maestro-and-unibot)

### Inferences
- Users of these bots typically trust the bot with a hot-wallet private key, or give a router contract token approvals. Losses can come from the bot itself, not only from bad trades.
- The video's implicit promise ("run the bot, make money") omits custody risk, which is documented at the very platform named (Banana Gun).

### Gaps
- No 2025–2026 bot-specific exploit was identified in this pass. A targeted search (for example, Trojan, Photon, BullX or Axiom exploits, or phishing "fake sniper bot" scams) would be needed to confirm there were none.
- Fake "sniper bot" scams (Telegram clones that drain wallets) are widely reported anecdotally, but no quantified source was retrieved.

---

## 5. Audited or verifiable track records versus marketing claims

### Takeaway
I found no independent, audited track record for any retail sniper-bot strategy or "named" bot preset such as "Night Sniper". Publicly available bot data is limited to platform-level volume, fees and users (Dune, DefiLlama). These measure how much users trade, not whether they profit. Self-reported marketing (bot blogs, influencer screenshots) is unverifiable, and the aggregate data in sections 2–3 points the other way.

### Cited Findings
- Bot-platform data published on Dune and DefiLlama covers volume, trades, users and revenue only. None of the dashboards cited in the major 2026 roundup report user PnL. — [The Learning Pill](https://thelearningpill.substack.com/p/the-state-of-the-trenches-h126)
- Bot volume claims are self-reported in marketing (for example, Banana Gun's weekly recap comparing itself to Trojan and Maestro). — [Banana Gun blog](https://blog.bananagun.io/blog/banana-gun-weekly-recap-august-4-10-2025)
- Wallet-level profitability is distorted by multi-wallet operators and bots, so even on-chain "win rate" figures need care. — [CryptoMediaZone](https://cryptomediazone.com/meme-coin-hall/pump-fun-who-made-money/)
- Academic copy-trading research shows that "KOL" or smart-money wallets selected by a model reached only about 70% precision. Manipulative bots (bundle, bump and comment bots) can distort the signals copy-traders follow. — [arXiv 2601.08641](https://arxiv.org/html/2601.08641v1)
- Aggregate insider versus sniper profits ($579M versus $31.5M) show that extraction concentrates with token creators. — [CoinStats/Cryptonomist citing Bitquery](https://coinstats.app/news/e65c9b320b047c3b6a5aaf3031eabc31602e28f39b33734cde6767cf9cf0aa97_Pumpfuns-antisniping-fee-coincides-with-41-less-launchblock-spending/)

### Inferences
- A "$147 to $1,785" clip is a single-trade or short-window screenshot. It shows neither losing trades, nor fees and tips, nor the number of attempts. It also shows nothing about custody risk. Selection bias (only winners get posted) is the default assumption.
- These videos are also commonly referral funnels. Bots such as Banana Gun pay referral commissions on referees' fees, so the poster earns from viewers' trading volume regardless of viewers' PnL. This is an inference from the fee model; I did not retrieve a source for specific Banana Gun referral percentages in this pass.
- One way to verify a claim like this is to ask for the bot wallet address and check its full history on-chain (Etherscan/Solscan, or a Dune/GMGN wallet-PnL tool), including failed and rugged snipes.

### Gaps
- No third-party audit of any retail sniper strategy's long-run PnL exists in the sources found.
- No specific information found on "Night Sniper" as a named product or preset. It may be a TikTok-specific label or referral campaign.
- Banana Gun's referral and revenue-share percentages were not verified from primary docs.

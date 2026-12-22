# The Sales agent, end to end: the ideal flow and where the code stands

Written 2026-12-22, after a Live sales agent sent nothing for a day. It sets down how a Sales agent
should behave from the day it is built to the day a buyer answers, stage by stage, and lists what
the code does differently. HLD-007 is the design; this note is the working checklist against it.

## The ideal flow

### 1. Built, checked, Shadow, Live

- The owner builds the agent, approves the brief, and the readiness check runs.
- **Shadow** is the rehearsal. The agent researches, finds people and writes their sequences, so
  that the day the gaps close, its work is ready. Nothing leaves the company, and the owner can
  compare its drafts with what they would have written.
- **Going Live** needs an approved brief and no open blockers. From that moment the agent's work
  is real: people it wrote to in Shadow are not left behind and are not written to twice.
- Each send action has its own policy (Off, Shadow, Review, Auto). A new agent sends under
  Review: every email waits in Needs you for a person to approve it.

### 2. Companies

- Companies come from search and from trade data (for example Volza imports), each with a country
  and a buyer type.
- Existing customers, companies another agent owns, competitors and do-not-contact domains are
  excluded before anything is spent on them.

### 3. The company's own website

- A company without a website is looked up once, in the data provider, by the name it goes by
  (not its full legal name with "SA de CV" and the like).
- Only the company's **own** site is accepted. A directory, marketplace, social network, trade-data
  site, job board or government site is never the company's website, whatever the provider says.
- Two companies going by the same name are not guessed between.
- A miss says why, in plain words: no company of that name, the nearest one, or more than one.
- Lookups are paid: a monthly budget caps them, and budget 0 stops them.

### 4. Profile and fit

- The site is read, and a fit score (0 to 100) comes from the agent's scope: target market, the
  category it sells, trade buyer or not.
- When the model is set up, it judges fit from the page and writes notes a person can follow.

### 5. People

- At a company that fits, the agent looks for named buyers (purchasing, import, category
  managers), one search per company, never repeated.
- Each person found is enriched for an address, then the address is verified.
- The outcome says what happened: how many the provider listed, how many were kept, and why the
  others were not (no buyer's title, no address, already known, asked to be forgotten).

### 6. Enrol and write

- Each tick, ready people (verified address, consent not blocked, fit at least 50) are enrolled,
  one per company, best fit first, within the mailboxes' room for today.
- Live: the person becomes a Lead and the company a Prospect when enrolled.
- The writer writes the whole sequence in one call; code checks and the AI checker run on it.

### 7. Review and send

- Under Review, each email is Pending in Needs you, and the reviewers are told.
- Approved emails go out through the paced sender: in the buyer's office hours, within warm-up
  and the daily cap, follow-ups only after the step before went and its wait passed.

### 8. Replies and stops

- A reply stops the sequence for the whole company. Opt-outs, bounces and complaints stop it too.
- Interested buyers become Opportunities. A person handles anything the responder cannot.

### 9. Watching it

- Alerts reach the owner only when something needs them: a real failure, a held agent, a bounce
  spike. A daily alert that is always false teaches people to ignore alerts.

## Where the code differs (2026-12-22)

| # | Stage | Today | Ideal | Status |
|---|---|---|---|---|
| G1 | 1, 6 | People enrolled in Shadow keep their enrolment when the agent goes Live. Their drafts stay Shadow and are never sent, and a company with any enrolment is never enrolled again. A Live agent can therefore have nobody to write to. | When the agent is Live, a Shadow enrolment that never sent anything is closed (Stopped, marked Shadow) and the company is enrolled again under Live: a Lead is made, the sequence is written fresh, and it goes to Review. The Shadow drafts stay as they were, for the comparison. | Fixed |
| G2 | 3 | The website picker refused only a short list of social sites, so a business-directory domain the provider listed for a company was taken as its website. | The picker refuses every junk domain discovery already refuses (directories, marketplaces, trade-data sites, social networks, job boards, government), plus catalogue directories. | Fixed |
| G3 | 5 | "0 people found" could mean the provider had nobody, or that everyone it listed was dropped. | The outcome gives the number listed and the number kept. | Fixed |
| G4 | 4 | A site that could not be read still gets a fit score from market and buyer type (often 55), so a people search follows on trade data alone. | Accepted for now: trade data is real evidence of a buyer, and G2 keeps a wrong site from getting this far. | Open, by choice |
| G5 | 9 | A JMAP mailbox raised a daily "missing refresh token" alert (it has no refresh token by design). | No alert for JMAP. | Fixed in `fff6d5d`; needs deploying |
| G6 | 1 | The outreach mailbox has no DKIM; the domain's DMARC is `p=reject` and SPF is `mx -all`. Mail passes DMARC only through SPF, so forwarded mail fails. | DKIM signing on the sending domain before cold email starts. | Mail server setting, not code |

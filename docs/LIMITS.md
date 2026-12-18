# What can't be done, why, and what we do instead

Each limit below has its evidence, and the closest thing that works.

## 1. No file check can catch every forgery

**Why it's impossible.** A bank's software turns transactions into bytes. If a forger writes exactly the bytes that software would have written for *different* transactions, the forged file is a valid output of the bank's software. A genuine file with those transactions would be identical, so any check that flags the forgery must also flag that genuine file. Nothing inside the file can tell them apart.

**Measured.** `python -m bench.stress` makes this attack: it rewrites amounts and every later balance inside the page's own drawing commands, keeping the font, order, metadata and protection. On the fictional benchmark's test split it could be made on 15 of 20 sampled statements (the other 5 had fewer than two salary credits). Our file checks catch none of the 15 (0 of 15 stopped).

**What we do instead.** Compare with the bank's own record received through the Account Aggregator (AA) network ([`src/doctrace/aa.py`](../src/doctrace/aa.py)). On the same 15 files, with a simulated AA reply, it catches all of them and names each changed amount. Try it on the app's **Live challenge** page.

A digital signature from the bank would also settle it, where a bank signs its PDFs. Checking signatures is not built yet.

## 2. We can't fetch live bank data

**Why.** Only regulated firms can receive AA data. [Sahamati](https://sahamati.org.in/financial-information-user-fiu), the AA industry body, says a Financial Information User must be registered with and regulated by RBI, SEBI, IRDAI or PFRDA. [RBI's circular of 26 October 2023](https://rbi.org.in/Scripts/NotificationUser.aspx?Id=12558) adds that regulated entities joining to use data must also join as providers if they hold such data. A student team is neither.

**What we do instead.** The comparison is built and reads the transaction fields AA deposit data uses. The replies in the demo are simulated and labelled so. A regulated lender would plug in its own feed.

## 3. We can't look up a UPI or NEFT payment

**Why.** We found no public service that confirms a payment from its reference number; banks and payment apps answer only their own customers.

**What we do instead.** Read the date inside the reference. PhonePe describes a 22-character RTGS UTR of the form `XXXXRCYYYYMMDD########`, with the date in the middle, and gives 16 characters for a NEFT UTR ([PhonePe](https://business.phonepe.com/articles/utr-number-meaning-what-every-merchant-needs-to-know)). Our check reads the 22-character form wherever it appears, including in NEFT narrations on the statements we tested. An older-style UPI reference starts with the year and the day of the year ([HDFC Bank](https://www.hdfc.bank.in/blogs/payzapp/what-is-rrn-number-in-upi-transactions) gives the layout as year, then day of the year, then a trace number; NPCI's name for the date part is `YDDD`).

**The catch.** NPCI advised banks and payment apps with more than 100 million transactions a day to use a revised reference built from a trace number, and told those that check the `YDDD` part to remove that check by 31 May 2024 ([summary of NPCI's revised reference circular](https://lexplosion.in/npci-revises-retrieval-reference-number-in-upi-to-avoid-duplicates-psps-and-banks-to-implement-revised-rrn-and-remove-validation-of-yddd-by-31st-may-2024/)). So one UPI reference without a date means nothing. We only react when, out of 40 or more, almost none has one. This check will weaken as more apps switch.

On our own 10 genuine statements, all 166 long NEFT references contained their own date, and so did 1,344 of 2,283 UPI references.

## 4. A scan can't prove where it came from

**Why.** Printing and scanning keeps the picture and discards the fonts, writing order, software name and earlier versions.

**What we do instead.** OCR reads the table and rechecks every sum. A number typed over a scan in a PDF editor can also give itself away by lacking the paper's grain, but that check found none of the numbers painted into the scans in our stress test. The broken sums and closing balances caught those. On its own, even a clean scan is never given "Continue"; we ask for the bank's original or an AA copy. The bank-provenance check is not run on scans, because it reads the file's own structure. The scans in our tests are simulated by a program, not made by real scanners or phone cameras.

## 5. We can't claim real-world accuracy for rings or machine learning

**Why.** We found no public data set of Indian loan applications labelled with real fraud rings, and lenders can't publish theirs. Our ring results come from a simulated stream and our model's training data is fictional.

**What we do instead.** Every number names its data set. The learned model is tested on forgery kits it never saw, and the result is why it only advises: the rules caught more unseen kits than it did (233 of 240 against 192 of 240, fictional kits). That comparison favours the rules, which we developed on the same kits.

## 6. Fewer false accusations means some forgeries only get a question

Removing a password, or forwarding a file through another program, changes the file's wrapper just as an editor does. If only the wrapper differs, the strongest outcome is now "ask for an AA copy". A forger who changes content and leaves only wrapper traces gets that same question, not an accusation.

## 7. One computer can't fully protect its own records

Sign-in, the decision log and its checkpoint all live on the computer that runs the app. Someone who can change files there can delete the account file, which reopens the app as an open demo, or rewrite both the log and its checkpoint.
**What we do instead.** A missing account file opens the demo, so a fresh install or a judge's copy works at once; an account file that is empty or damaged keeps the app closed. The log shows a changed entry, the checkpoint shows removed or rebuilt entries, and new decisions pause when entries the checkpoint covers were changed. Signed checkpoints kept on another system would close the gap; that is future work.

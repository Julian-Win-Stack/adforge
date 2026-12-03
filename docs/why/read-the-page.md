# Reading the page

You give the app a product link. It gives back this product's text, price and photos. The whole ad is made only from these ([ADR 2](../adr/0002-facts-come-only-from-the-page-and-the-user.md)).

**The problem:** a page shows more than one product: bundles, "you may also like", reviews. Once, a sweatshirt ad described the fit of the sweatpants in a bundle on the same page. The sentence really was on the page, so the fact check let it through.

**Why 3 Firecrawl calls, not one:** Firecrawl opens the page in a real browser.
- **Page read** gives all the page's text and every photo on it. That's about 60 photos on average and sometimes hundreds, review photos included. Picking the right ten or so out of that is really hard. The text is more reliable, a bit structured, and easy to filter. So I only take the text from it.
- **Marked screenshot** scrolls the whole page, numbers the pictures and takes one tall screenshot. The picker keeps selling photos wherever they appear, including the big photo at the top, bundle items and versions from the page's choosers. It leaves out distractions such as pictures that send shoppers to other products, logos and pop-ups.
- **Product record** brings the shop's prices and official gallery photos. The gallery can include versions the page loads only when a shopper clicks. The picker adds distinct gallery shots alongside the page's photos.

One model call marks distractions and buyers' words in the page's numbered text blocks. The shop's words stay in page order, including top-bar lines, bundles, offers and countdowns. The filter removes distractions such as navigation, sign-up forms and rows that lead to other products. Code takes the words directly from the page and appends prices and declared product data. Prices still come from the shop's record or from the page when it declares a single price. Pasted pages follow the same rule. If the filter fails, the whole text stays and the failure is recorded.

The Producer sees up to 20 entries of buyers' reviews and shoppers' questions and answers in their own section, at most 800 characters each. The app records when those limits leave anything out.

When the owner sends two to five links from the same site to a chat without a product or a comparison, the app starts comparing before the Producer takes a turn. It uses one Firecrawl page read per link. The text classification also checks whether the read shows a product, and the comparison shows up to eight photos declared for that product. If the owner asked the Producer to choose, the Producer says which it picked and why while the chosen page's photos are being read. Otherwise it asks which product to use and waits.

For a compared link, the full read parses and checks the saved Firecrawl page answer while fetching the marked screenshot and product record. It fetches the page again if the saved answer fails the page check. The Ideas card follows once the photos are ready.

After a worker restart, comparison reuses the page reads it already received. If a request may have reached Firecrawl but its reply was lost, the comparison reports that link as interrupted and carries on with the others. A new comparison can try the link again.

Stock comes from the shop record or the page's declared data, by option when available. Rating and review count come from the page's declared data. The Producer sees `not on the page` for missing stock or rating. A sale deadline comes from the page's visible words. If those words give no deadline or show only a countdown, the Producer asks the owner before using one in an ad.

**Still can't read:** TikTok Shop, Chewy, Target, Temu. The user can paste the text and photos in instead.

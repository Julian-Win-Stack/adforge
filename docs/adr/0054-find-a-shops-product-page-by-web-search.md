# Find a shop's product page by web search, with its own list as backup

Approved by Julian on Dec 22, 2026. [Spec #2012](https://github.com/Julian-Win-Stack/adforge/issues/2012) · [ticket #2014](https://github.com/Julian-Win-Stack/adforge/issues/2014)

## What we saw

A shop that replies to an outreach email gets its own link with its product already filled in.
All we know is the shop's website, its name and the rough product name the first email used. That
name is a cleaned, shortened title, so it rarely matches a page's address or full title.

On Dec 22 we tried two ways on the same 60 random shops:

| Way | Right page, or the same product in another colour or size |
|---|---|
| A GPT model with the web search tool (GPT 6.3 Astra) | 56 of 60 |
| The shop's own product list, matched by name | 44 of 60 |
| Both | 59 of 60 |

The search also worked on shops that aren't on Shopify, which the list can't read. But 2 of its
60 answers were dead links.

## What we decided

The search goes first, code checks it, and the list is the backup:

1. A model searches the web and answers one link or `NONE`.
2. Code opens the link. It counts only when it loads, is on the shop's own domain, and declares
   itself a product's page; the shop's home page never does. Its name and main photo come from the page, never from the model.
3. Otherwise the shop's list is read in best-seller order. The first product whose cleaned title
   is the rough name wins, else the only product whose title holds every word of it. That page is
   opened and checked the same way.
   Samples, gift cards and the like are skipped, as the outreach finder skipped them.
4. Otherwise nothing is found, and the shop is asked for the link.

The model is `gpt-5.6-terra`, because the main Azure account serves it with web search. The
finished code, run on the same 60 shops the same day, found a page for 57. The 3 misses were
answers that no longer load and names the list couldn't settle. The search cost 5 cents a shop
on average and took 5 seconds. Each web search is priced at OpenAI's $10 per 1,000, on top of
the tokens; Azure's page gives no price of its own for it.

The model is asked once: while it is down, the list is quicker than waiting out its retries.

Web search is given to this purpose only (`WEB_SEARCH_PURPOSES`).

## What we turned down

- The list alone: free, but it missed 16 of 60 shops.
- Trusting the model's link: a dead or made-up link would reach a shop.
- `gpt-6-luna` and `gpt-5-mini`: cheaper by a few cents. On 12 of the shops both answered `NONE`
  for one that terra found.
- Taking the first of several looser matches: a wrong product is worse than asking the shop.

## What would change our mind

Shops often changing the product we filled in, or a search price that makes it cost more than
the ad's other steps.

## What it changes in the app

`backend/jobs/product_page_finder.py:find_product_page`, the `find_product_page` purpose,
`WEB_SEARCH_PURPOSES` and `PRICE_PER_WEB_SEARCH` in `backend/gateway/catalog.py`, and the web
search tool in `backend/gateway/openai_adapter.py:complete`.

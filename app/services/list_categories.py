"""Built-in keyword table for shopping-list category inference (Lists,
slice 17E). "The list knows" -- the owner types "milk" and it lands in dairy with
no picker, no prompt.

Category order matters: `services/lists.py::board_view()` groups a shopping
board's unchecked items in exactly this order, with `DEFAULT_CATEGORY`
("General") as the always-last catch-all for anything this table doesn't
recognise.

`services/lists.py::infer_category()` checks a per-name override FIRST (see
`ListCategoryOverride` in models.py) -- once the owner right-click-recategorises
"special k" into a category this table has never heard of, every later
"special k" gets THEIR answer, not this one -- and only falls back to
`categorize_by_keywords()` below when there is no override for that name.

Matching rule, deliberately two different shapes for two different risks:
- A keyword containing a space is a SUBSTRING match against the whole
  (normalized) name -- "paper towels" has to appear as that phrase inside
  "bounty paper towels", not as two words that could each belong to a
  different grocery.
- A keyword with no space is a WORD match against the name's own tokens --
  this is what keeps "rice" from firing on a hypothetical "price" or
  "riceland" while still matching "brown rice" (tokens: brown, rice).
"""

from __future__ import annotations

CATEGORIES: tuple[str, ...] = (
    "dairy",
    "frozen",
    "produce",
    "meat & seafood",
    "alcohol",
    "bakery",
    "pantry",
    "household",
    "General",
)

DEFAULT_CATEGORY = "General"

KEYWORDS: dict[str, tuple[str, ...]] = {
    "dairy": (
        "milk", "cheese", "cheddar", "mozzarella", "yogurt", "yoghurt",
        "butter", "cream", "sour cream", "half and half", "cottage cheese",
        "cream cheese", "eggs", "egg", "parmesan", "ricotta", "brie", "feta",
        "kefir", "buttermilk", "whipped cream",
    ),
    "frozen": (
        "ice cream", "frozen pizza", "frozen peas", "frozen vegetables",
        "frozen fruit", "popsicle", "popsicles", "waffles", "frozen waffles",
        "sorbet", "gelato", "frozen dinner", "frozen fries", "fries",
        "pizza rolls", "freezer", "frozen shrimp", "frozen burritos",
        "hash browns", "ice",
    ),
    "produce": (
        "apple", "apples", "banana", "bananas", "orange", "oranges",
        "lettuce", "spinach", "kale", "carrot", "carrots", "celery",
        "potato", "potatoes", "onion", "onions", "garlic", "tomato",
        "tomatoes", "cucumber", "pepper", "peppers", "broccoli",
        "cauliflower", "avocado", "avocados", "grapes", "lemon", "lemons",
        "lime", "limes", "strawberries", "blueberries", "raspberries",
        "mushroom", "mushrooms", "zucchini", "squash", "corn", "cilantro",
        "parsley", "basil", "mango", "pineapple", "melon", "watermelon",
        "peach", "peaches", "pear", "pears", "plum", "plums", "ginger",
    ),
    "meat & seafood": (
        "chicken", "beef", "pork", "turkey", "bacon", "sausage", "ham",
        "steak", "ground beef", "lamb", "salmon", "shrimp", "fish", "tuna",
        "crab", "lobster", "tilapia", "cod", "hot dogs", "meatballs", "ribs",
        "chorizo", "deli meat", "pepperoni",
    ),
    "alcohol": (
        "beer", "wine", "vodka", "whiskey", "whisky", "rum", "tequila",
        "gin", "champagne", "cider", "liquor", "brandy", "seltzer",
        "hard seltzer", "prosecco",
    ),
    "bakery": (
        "bread", "bagel", "bagels", "muffin", "muffins", "croissant",
        "croissants", "cake", "cookies", "cookie", "donut", "donuts",
        "tortilla", "tortillas", "rolls", "baguette", "pie", "buns",
        "pastry", "pastries",
    ),
    "pantry": (
        "rice", "pasta", "beans", "flour", "sugar", "cereal", "oats",
        "oatmeal", "canned tomatoes", "soup", "peanut butter", "jelly",
        "jam", "honey", "syrup", "salt", "spices", "cooking oil",
        "olive oil", "vinegar", "ketchup", "mustard", "mayo", "mayonnaise",
        "salsa", "crackers", "chips", "nuts", "almonds", "cashews",
        "coffee", "tea", "broth", "stock", "tomato sauce", "noodles",
        "quinoa", "granola",
    ),
    "household": (
        "paper towels", "toilet paper", "napkins", "dish soap",
        "laundry detergent", "detergent", "trash bags", "aluminum foil",
        "foil", "plastic wrap", "sponges", "batteries", "light bulbs",
        "cleaning spray", "bleach", "paper plates", "ziploc bags",
        "hand soap", "shampoo", "conditioner", "toothpaste", "dish soap",
        "air freshener",
    ),
}


def categorize_by_keywords(name_norm: str) -> str | None:
    """`name_norm` is expected already normalized (see
    `services/lists.py::_name_norm`) -- lowercased, whitespace-collapsed.
    Returns the first category whose keyword table matches, or None if
    nothing does -- the caller decides what "no match" means
    (services/lists.py falls back to `DEFAULT_CATEGORY`).

    Two passes, deliberately, rather than one lookup per category in
    `CATEGORIES` order: a PHRASE (a keyword with a space) is checked across
    every category before any single WORD is, regardless of which category
    comes first in `CATEGORIES`. Without that split, "ice cream" would land
    in dairy -- "cream" is a perfectly good dairy word on its own, and dairy
    sorts ahead of frozen, so a same-priority scan would match dairy's bare
    word before ever reaching frozen's "ice cream" phrase. A phrase is
    always the more specific signal, so it always wins first.
    """
    tokens = set(name_norm.split())
    for category in CATEGORIES:
        if category == DEFAULT_CATEGORY:
            continue
        for keyword in KEYWORDS.get(category, ()):
            if " " in keyword and keyword in name_norm:
                return category
    for category in CATEGORIES:
        if category == DEFAULT_CATEGORY:
            continue
        for keyword in KEYWORDS.get(category, ()):
            if " " not in keyword and keyword in tokens:
                return category
    return None

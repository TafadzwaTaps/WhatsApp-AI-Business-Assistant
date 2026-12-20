"""POST /products must not drop category and description (the route has its own request model)."""
from crud import products
from routes.business_routes import ProductCreate


def test_route_model_accepts_category_and_description():
    p = ProductCreate(name="Sadza", price=3, category="Meals", description="With greens")
    assert (p.category, p.description) == ("Meals", "With greens")


def test_values_reach_the_insert_row(monkeypatch):
    rows = []

    class _Query:
        def insert(self, row):
            rows.append(row)
            return self

        def execute(self):
            return type("R", (), {"data": [{**rows[-1], "id": 1}]})()

    monkeypatch.setattr(products, "supabase", type("S", (), {"table": lambda self, _n: _Query()})())
    monkeypatch.setattr(products, "_has_product_col", lambda _c: True)

    products.create_product(7, ProductCreate(name="Sadza", price=3, category="Meals", description="With greens"))

    assert rows[0]["category"] == "Meals"
    assert rows[0]["description"] == "With greens"

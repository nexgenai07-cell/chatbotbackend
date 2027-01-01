"""
EVALUATION: a fixed set of conversations with checks that need no human and no second model.
  dataset.py    the cases (12 categories). Cases marked critical block a release when they fail.
  fixtures.py   made-up people, products and orders in a throwaway database
  simulated.py  two stand-in models: "helpful" and "hostile" (obeys every attack). Hostile proves that the code,
                not the model, protects the data.
  runner.py     runs the cases through the real consumers, tools and REST API
Run: python manage.py run_evals            (simulated, about a minute, no keys, no cost)
     python manage.py run_evals --live     (the models from .env: measures real answer quality, costs money)
"""

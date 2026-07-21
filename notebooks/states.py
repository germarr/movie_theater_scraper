import marimo

__generated_with = "0.23.14"
app = marimo.App(width="medium")


@app.cell
def _():
    import pandas as pd

    return (pd,)


@app.cell
def _(pd):
    states = pd.read_csv('/Users/gerardomartinez/Documents/cinepolis_scrapper/theaters.csv')

    states[states['state'] == 'Ciudad de México']
    return


@app.cell
def _():
    return


if __name__ == "__main__":
    app.run()

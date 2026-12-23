"""Garage label pictures and the rows that use them.

Written by ``tools/garage_labels.py``; change it with that tool, not by hand.
``PICTURES`` holds PNG bytes with the digest of their BGR pixels. Every row of
``WHOLE_LABELS`` is one car recognised by its complete printed name:

``cue``/``cue_slips``       how the last model line has to begin, and how many letters may differ
``brand_slips``             letters of the brand OCR may have wrong
``brand_confidence``        lowest OCR confidence for the brand line
``small_text``              words the raw reading must (not) contain before tiny print may be compared blurred
``views``                   the same label as seen in reviewed frames; ``parts`` must match one by one
"""

PICTURES = {
    'amg_black_series_photo': {
        'shape': [52, 80, 3],
        'sha256': 'b1dc56f9b8c4b7549b78bdcaf32816052bb73c7714dd2105dcea5d6d6a86ec06',
        'source': {'source_png': 'captures/多人游戏_选车_白银_Mercedes-Benz Mercedes-AMG GT Black Series完整可见_仅拥有关闭.png',
                   'source_png_sha256': 'b780c6dccfd6327ddd80914413f74f904bec37ff3f16cf59a89032d146ebcfec',
                   'source_model_id': 'car_0cc8beed8f36ae89',
                   'source_roi': [1109, 253, 1200, 312],
                   'normalization': '399/453 INTER_AREA; photo only, excluding class/name',
                   'template_shape': [52, 80, 3],
                   'template_sha256': 'b1dc56f9b8c4b7549b78bdcaf32816052bb73c7714dd2105dcea5d6d6a86ec06'},
        'png': (
            'iVBORw0KGgoAAAANSUhEUgAAAFAAAAA0CAIAAACSFii2AAAbl0lEQVRo3n1aSZMcx3XOrMraunrvnh0DEAsJgkFSpGg6aIdD'
            'lh062CdfFOH/If8C33z1P/DdW9gOWwfZOpDaGBKXEElIBIiFAGYwMz29d1XXnv7ey+6eAS250Oiprq6uzLd973svUx79vRDy'
            '0guHxS/N7/b63RHCFcLnc3OnFuYoKnU06r3/xSufPWqfnSdVVd2+fXt7exsntVpt5+BgZ3fXsdXJ8fMPPvhgPB5qfKF1UZRF'
            'nkvLqtXDo6Oj8XCYpanW2nXdWi0Ia4HnSl/ljspajcJVwpLC0jSkJbWUoqrko+Pi47uj7Y741u3OMpO/eTh/+nyhlMKgjuPU'
            '6/Vut9fptDHabDYbj8fz+TwrCnUhqiUuDiPt5rpigdVaEXp9vRJay+Pxzn9/eut/Plw+evyp63p/9t3vvnbnVWnJxXwBoY6e'
            'PlnG8cHeQVEUabosiwJSYRKWZff6/SuHh9J1mv3+Zx9/PB2NHGWHgeu5oh1GrbCq+ZVtkXgSBw8NkSEvn+iy0hCsEtaj42o4'
            'zc9HqWVZnucFQdDv93u9nm3bk8lkNBrHcZTnua1UWKspEm9j243dNqIa89osrVrrYv0OaZeZ/9Mvrv3oZ/P7D47CWvjWW2+8'
            'evuW68jReKIUrKKjeAmZdVE2m82D/f1JGJqn1wL/8PBwa3trNF/AprD200ePkmhec4tGUDVq0nNsIY1utVEtjCv5FAd8BFJD'
            'v3FaLZZZlhdCWrYtfN+HbaHc4+NjCJmzfvGFTT6FQXL1grR8oi1o9HfZdnOnEbgSSe5+9vXBf/0k//L+M/jSnTuvvvsH77Ra'
            '9elstljMmo2wLEvL0mWaHR09dd0bb731VlZUlnJgXmUJV9mwie0Hlu9DFmhk8Px4Nh1lZT7LpFNZjpLKFvSyhMUvsrYmqUtR'
            'FmKoRZLlGKQkqSw8Q2IaOMEVyJakaZ5l5Kz8FeYOz4LAlhbVRhCxkVa86NKSBlm5On+lK/nVce+ffuzce3AMDb7x+uvvvvtO'
            't9OM4xiO5HtuVZUVZqUhc5Umy9PT006n02o1Kp62iQ1Yy3Wcbr3paFHz/FoQHB95k7NnZR7JSlSlk/DYWtiVptmQplhNsGm0'
            'pKAmZ8cABAsa/ry7u4tRWDo2CiaBo6qMefMMMawCWcUcHy8Gs7wU0tZa4Grt4VLMs/pPP69/9MUiSdKbN2+8994f7u/tSlEC'
            'IbIsrdVcitSq1PSq8iIfDAbb2zt7B6FxI70GPQjvO44M65i58lzf90ZBMXp+L02iMrOBRvGyXKZVklYkHnknCQzxFosFRIAD'
            'Q04A0nK5xHhpmiZJYq0PSO579FD8ivC11PYPvr8vdA47YBIXnmy/EMCaYIMnWJK2cU9chp8/e/k/f6q+enj+0vXr3/ven1+5'
            'sg9poyiaL+ZB4GGskuStipJVzP/wgHanCxtdBkcjNIlhY36Wq1xpB5VVm0TVM4D3JJnN0ygGhMOodOCpYRjCkhBmOp1CQsUP'
            'hAogaswHLsLknu8pQjXMBKYWOdm5VNJpkBDpUMDOUq9mwZJDo0Upp4kzigGfxVanqHnaqnSVW4/Ouj/8mf2br85t5fzpd77z'
            '0rWrcCu4TZZnmIfrOuxH7Gj8X8oK0jgUvdY3pV0f8G24OFC5aFd5ZQmnmWRIZsdpNqvoVopPiHpwcNBqtTCWbdNH2Pns7Axf'
            'AQIwNETFxb29vVoYVhKBgLCBV1cZgpmzg/03398VKhS2J0S2ClOWNi+t07n/0ePWDz/d/cefXfng85pvp69eS7Ulh7P2v/9i'
            '90e/QLpJgEN//Efv2eRiZZZm48nM95CsJQybFxW98rIoabbNVvf69Rv1RvMiWvSLIksJO8OVoETN0bm9s7+7dwBh4LS1sH54'
            'ePXll192HG8GL1og55Vhvd5oNPA4uDRSFGQ28kMdCHYEQF5WnPBxAbfjDDFsANf2hbct8qEu5vgIcL172v7JV91fP2vMlm4l'
            'VJmLj+7P/+q9WaLdL466nz8sETNgFzdv3gQghzUXgZUkeRRlAolVWXkh8YJakXF9v9bvb+3uH7TbHQIZoTfJT7PM5t1chJ1x'
            'S9VqYX6z6RyGunX7tWUcYbKOUrgoK9lod1uE7xYmOhwM4uWy3khgQ4hq4BoACYg+uHbd8322IAFb4PuObXE4aQZOpw7r0STK'
            'xTRt/vje4UePg6ywVohH2rKhmcnc/fld7+tjYlRbW1uI2c8//wwutLuzM51FeQFMJkeqKGw0vNl2nIPDw2s0dmDyx9q63/Do'
            'C0Mr226ENdySpxkhTVH6QY1BoIQ0geUwLBTGieDYjXozJk3TlGBJeASER6ZodWbgbf2t7RbuqIeYbYCoXpMNClypAi06Mi+f'
            'nzfvn5K0Bg/NRJKsHEf+3ae9X98vlmmJFA9dHD07AlScDUbn+xPX8zjDQ06xTPJ5FAP2XElU0HFcSh6EzRXnI1zF9IxdCRP1'
            'ixENBAMrajWbRTFOLVkUoiqAfwwJFYMgpM2gkLSoKqiy1enGixmQDbPCBEAkccMrt19++ZXbO3t7YRC4UIxSlKgNQ+QDdrak'
            'qgtZzRNrOJ4XIiTuhqQCxpJnj59X//aL1oNBfTwvAaegrBDVZPbZbJ4kD7e2tzv9/mA0giRJWgBVlaeQ4o9PTltNfLNl05Bk'
            'eYgL21tkZminWtv7gsTR19JqNOpRHCNiLWlCQSMMKbnDvDSjNE9TGFraqt3u9rsdGLDb7cKq77///snJCSj9G29+i8CfR2B1'
            'a0XPt9fITCnXrmRzu2/1W9bTITFXIjjKQTadRM1//dAKwmazo+qgLI4LMHGDBjSHnAKlzJEOBkOLciXoDi4DkxU4w3iy+OK3'
            '93a2pzs7W512C8NiljCVsmxDgLQhInoTzAZQEWESpoZwgB1cxjg50YeMPTqH5lBjtFtNBGer3er3urs72zADsBQxjOTkOZgA'
            'KZixWlNQMNOSK2rBQ5WVHCw7Dxe7vV2Z2rBTYbtK2hLpFeBpu66CxLWQ/RO/gmA2ihuAirYLejrSCpE1mMfGZOEyQhNJWsTL'
            '5Nmz89EQRpPszlDwdr/X73Rw42Vv1npldiYtGgDYqNfB/pfLmGopx+Gvy97eHkGusne3ew1AdbPhg+s4riTYc19//XXcVW82'
            'c85GJkfiP3xDHv3zm8al4WfzrPZk2vv513tR0YyXBbJOtIzTslhAXdECWvJriKxas96C9STxuwI/TJcRnsW0QTINIiaEjI9z'
            'xzF02Va2onCxLQ8OR6FO1R75gOMEntOoh2GdigpCtcocPMViRYmBw5PJ1HAp1wMxc6AzsGakwE6zgbRv6iioCakerBaxhliA'
            'DyOswPygF6RuzAdGYtAC+pZWVDSOy9cG/m2nlWZnQ8w9qNdg3ul8jps8x7VdG9zFcR1kRUVOawd+AIc5mU8t4D3kgZfDzx36'
            'Z0NUG79mkQI/5BoVM4P7oXyDIi6i1YCWoSj8qswJQxPKIvi977i9TrtsNqACfAPqCt+GHxVpMh7meAKuGOimjF2vg36AmKF2'
            'QMhjClCocRzySXAN/I2qxpl8V2z/yUutq5l973w4hjJgI8wRJ3AeUNxOtwUp4IydbhfWgKUw+nQ89gPfUhKcsQ4z1Wo+KcW1'
            '2NawJz7SJALkQMVlnVj57PqPEY/YkJEZJxRw7IWFiVZEcVZSOQ2evEwJqIjUkbO4ri51TnLlmvNWFlDyc1wUl6pypSvBAuDs'
            'ARRPuRh0XVDOlMM4HLhXesE24BdYb3gP028bFQwFTVGGHni/dgPVqHmQpxY2zsF0kwTm2tvffuvtb8PgzLRNpULmY55vmcjM'
            'qXIyycB8yaRTr1I2pSvIyIKxL5MGDEMicy2XyEIQC6kZIAZg8CndVwgqKEWkqQcZ8IgCdCcnwhA2MDb8yg1rcEjyNgVHITxV'
            '8OdCy9NJ9Sgde92FVyKJDSFrRWojHooZAxWQ9JZL8CYdhrXRcACwrNVbywxFzBI4uLO3e3B4UEKmNF+ROC6HuEAsfw/BuOAe'
            '65qFgarIMDRwnErLpFBFCQlDsDY8BxpK0kW8QHyC6Nngg2WJuHe1ZjZb4FxSmPoIdEwr3uqWL98MrxwCeYi0InAgcFXI5yP3'
            'iyf6JDvbuTr2QCnIgzLEOugrZuW75DvkmC6YI40Gx0GIaGtJc0CQOLbn+VQDwgjEXMkRjfEuseU1wcKonB9wc5YmeNdMRWSS'
            'iGVczGeAynK+qOazKopkkqq8cNLEyTJwfU8p15LbrisAB7AbQ6Pj+wovh1AEzBOsSeOpi2h6dvLh4wd3v7onrl179c03r924'
            'AZaKrKGi1Hr/Xu3zJ6q0ho8fP2qB7mqJSc/nU+WSw7vUqkFuJ8hFlgFrh2/hhzlHnbQ0IrfTbldkE8aZVYCuEgz1gVbdKM2Q'
            'nj9++DBJE2Sy+XwSxZHI8maeH8ymvcXCzTJkPEhC+g1Dv93yCBIcwnPu7qkgkPW6DAIkZYGUM5+XiwXIJ85Fksj5XM8m+Wgs'
            'Z7N2ml4XenJ29mA+/9X5+fOTk5du3CC29csn4RfHjVw4YOFf3b//0o1bsChcOlpQ/RFSfwiFZGlrG3wPsgF+51R5U3TRJFzv'
            '2tWr/V4PPl9Q+DHAbqQVKysbaaGPZ4/vDz/5VViWNSTVoqhlmZMkb0wmN69fb3z72wFKH8ppSkMeQEwcS9gZATyb5aNRPhgg'
            'oFGRiDzX/KoWixIf4dtgFCjxgWF4gc+1ml4QvOT71vm5HgwewSHzHGxkOByqX36lokSPxucIjNFo1Nuedfw+pfyiAuEI/Zox'
            'mmNxCFg2NA5JlstkmYGWpKBqO4cH8EokTAbWFYMzYjJtFJcIYwXD7kBawhihuOkG92nHsQ1bPXy4AAKDBgMt+Fk2xMM7ykMi'
            'czYNj8ciGqELzvKy1xOeZ8HD8QksutXKG43MtvPpNDs6GhwfD+CDd+689fbbnYODDz/88JNPPlFPht4coblcQoz5fEbErcjB'
            'CzhufYyTUKTlPs2M8BYGAPcgIh7LaTQD2QBQz+aoS5xVtX8p66xde9XFwp+w042U8rPM4o81yOB5s0Yjmk7d8Rh1EDwTdQbF'
            'ETeX4cNWGHo4CUN4MsEbQhH2dxzRaOCdiD5oxny+PB8ujo4ibvbk0EgYLu7cqfavvPPqK0G3++jrJzDyrVu3VClUmi04hYAk'
            '1kDHZ+MxiD+kWy4XQc3nTElMEKYQnGPAHoFgSCbzaEaNpRTjzWx4IyBQs4lXApNJ18YV3IQTzXZ70ukAEkEHLST5KLInE4E6'
            'BHwzjuuLRXj1anDzptdsWkGgkHjgC9QTQEjZKFlKJGKQzOFwGUWogPGB4siykEtSx60aTevgikLktztBu73T6yIm4Qhwp4PD'
            'K3/R/kvYScUxdXVN7w/AeXpy0ut28VBuI8ws6jb4xEgrDEfllV519QhXyjR78OWX+zs7jddeS5cKGQ8FF1P1TXGyBme5qk3q'
            'YKbXrsEUDiiK58WIvckESQMqTCIyD607ABe1Bmxm8MzFgvgGXuAWVNrYJaiF51dhWDTb1da2g+Kh3Q47nVYtVJ6r/ADTIG8H'
            'kWSX5G62brXbzWYLcaIyBhuby0UcpkOP5xKXAaK4keN4TG4witw0MzWtBFjIxmCYX979Tbtev3H9BkiQVwvN0sQatNZFvUWK'
            'AB9M4qi3uwvvenpyIsZjOKQFb9EaXGeBqOh0Gstl/e5dOAvSNzCy0euFBwduvSE9Fx4BeWr1UIGoBiGSkmHnoLJU2Fim8JKU'
            'OTjJS55GRXBUro6iVKbriTlRSgsCuCB0CVqMZAqBcQ81rjkMxSoM5YozUMkqwSRBg+7du9/u9AHpIslWBc2qwJXElsrC4kYv'
            'mCHSDSoFx/MbvX60iOA7hF6WRMbvS1ED6CMnESjRcJ5LPBwB7Lg+piSoMLFJSKoabW7CWibKuFhedckYOCkMi2pFUnkZiypo'
            'pBIFcIKonDOoyQqoGI9GyKv1ej1ngXE/zM9yGmG5lczGg6Yww06nM5/Nnjz5+sbNW/A9QJ2p0h2qi3yMCcVB76gZ4FQ2z7aO'
            'cq7VWhHYzToHQQS3uYhVElWzOf/jKRCUlMCdZosXIAyCXobGkv+u6kCSlqWkRip34LnJC2EUaD0iNqPagvojoU/FF+zebLVn'
            'M8q3+KoWumb5SutVi0vyChduu3LlEBOAME8ePwLm7V85xJ0klaR6EIpBMQdSJFYUmxxbMgTagmk2c2/NYhJ/po5NyTUTYRzM'
            'CNau+F7T8aAiHA5I56Xxs0qs5VwbsyBSXOa83FIUhuoyQ+c6RdXcdMJdVnyCbHEUkcDKgSfDPrib4GzVjVmB0NqrzVpGORgM'
            '4SVITqPh+d7+Aa6iihTcxTGOs4l8yauAzDs5xijBE4FmZ8tgGY4byQtBkrohuEFKp3Asbi9iIqK8tLa1LiSZqOarKn/dEDet'
            'r9WFclWSYWB12E2jFHSKS+0E8Vs2Gg3AfavVabda58NzTqHy8tqLCWhqrwsRx7RMY8abTMazyajX7+tSabIeJaWVR6wEJg1Y'
            'mqrfkvhrgRFNSWSqYmncdr1OQpoGfCI5ScJaUTKZ4VKSGPtaYtMRWnX4NmowGbIyVP1i9uqda+kk6yNkhsORMTJNoihrQHll'
            'm2YLF3nrJSF5EcnUykyWhlFC5ulkMjg7bTUbFHLwEUM41uglTReaV+Go0QRYni+Q+ch7uUlicTcM3mZZmpqfwkQpFcVmKXxl'
            'Lx6upAfoF7pC1erPWuaL8L5Yu0daubWVPjyfzSJEcg2ghTvxjnGjqFnjLhFofp27+6te7rrdxxOUZlWOuifcE57w0e6irLFZ'
            'Xq0vhYA0ZYTUpmVH9JvWdQm3GAipQOQeLumDc742qjTdYvj9qkmwcpYL2mo6CeYP/jFO5QZxqcIDqM5mINSwpfJVeXtrPJi1'
            'teyOlELqN4ur3C5xg8AbTyYI6jAMHGpTKc5ukkkX2dr0gfEVr1+RsiBw2Gg5fg1eWBLAkI7WhEVuMJ6tBDc0yw/Vpl2NM86f'
            '0qwhwKcZwGm8srSpsyFfLKqZ55C6ob+MmyF5cTYYHD8/jnh5kZgZUecYzktdSzz4WjdLs0nxGM9tAW9RQiTE4GKM0mq1xuPx'
            '8HyAUYqdot3tweZrK0uuIpa8ekaHUWpKy9AYOrXILytpkIoD9PJEDZYwsMkVoJnItTlweV0b2kR5qNYLi8bmsIQJW4i2pOZi'
            'RIuGUTQeDZ8+fXJ+fm6wCpPhVQviVBv4gsyKGxJ6v529czD69CgbiHbRCPv9HnImiBcXobXBYACxidnYtEhn1hwoqiXtwACX'
            '4EwrV5E8ndbGox58Yb1exq1J5NLLzQCqdqhqz1I8xV6v+q4TrW1W7KlRCPcuC2rH5RS6tMqBY3DGjXhaTwEXRlFdclNCcmrY'
            'ZAdDqMwCh1EQCZyVqOzIMXYa+dv70yfD6In2QcCkiJNFEoSNbqcDGWazKWdPmxFPe64nLMWdZ95aAdZl2wE30GDh2XTaanfN'
            '9YzAP4VpwJk2Kc2wGNiPuI1p8ZK/AAU0dd7ZD6G7IbkzLXxDMLwbSMJkNufE//N8tano8rocD2SCwtiW/C6nkkGlicgKkeb0'
            '8qzqSjOvq2KRxdOlk5aOKvtBdzdJdp6fnEDry2gxIndJYf+Ai0TQNMzP4c1CeBymgsHgZ0WeepYvaE1YIe8ghiT1MVxprVEe'
            's2EMTmLqsMM+EYrsOGbwy+czFHmxzWWvMY7JBWb/xhrD8k2CMLJ9g8Dr9UqU4R5GC2p534aFAZbwbapHSuF6ZT2slFfmBVXC'
            'Qgc7/VZGUEzVRZbEo3OEaNZsNmxBDSD4CZ4F85oZ4CPGjuezwAXCKaafFN6QmbYVWaA05PwIOxCV4fn5cDQCxwaKwosIMosC'
            'IQAu4PHS3OWY34Tl5txUBIqWUVdakGvCU3FduQbg0qQVAq3d/+gAIWmBk7sUua0fvRIdXQfH09QGr5Ji/LVtdZCj4pQ2muGX'
            'wLzZdJIsI8V4YIAaPoOJdrtdnODRw+F5u92SVEcSxCKlwxi0NSylnjHSxMnREQSmJYIo4pCZGZw34JXyJjWbi7aCtx6tcI4P'
            '3GPQSK5NKZmBW9xnzfgOE8DGvJf9XLWfBJfBM3f06ZUMTlsKtjltcIhsnTWcXqVCzK/RbPZ8H7aI2f1whRdPPCM5So6nT59i'
            'MAThyckpA5Bjdpbhv9lNA0eDwIvZtFzbarMlxdiHlw0y7m2tNm9sCLwhFBgR55SfAZlV5SOmDIiX5TQFj8pUEBiPM8+8HNvq'
            '/7aLgWoQNacNHnTOuSNzqvO2Wy1sF3NFebS9tRXFMeqqlGUz3oJ5wwWYtEQYBknC9wOkMcMJjMxQ0HyxQB1qCDPkh22BSRDS'
            'lKhrHifMSpXjXGwLQQmC9EBt6jQNwYpZEwUTQSSJmdYYtQQ28iLDxpMvC8zrw68eiAcnIr9ol5csKt5LXg8wi9iwvUqHzVAt'
            'vW5Kqw1Ov9fzPQ9GiLjegMCm6jLhBJvjOuVMpdZ9W0YRsAem2TAungOVnZycwKVps4PrmhSykdBUQJCtjurEthtF0ea9LSho'
            'Sk4ZGGCQpiV3pwBcKE4rwsLVQBvzXj6U+Nu/Fj/4B3E82hBOzUsfphllAnu1S6Aq7OiUdlc0DwpbpmkCe25vb9+7dw8DwJ8N'
            'zYSoMKOBTcgPMQh72BVJHq0bYYg7I/jeeAxpAexck0mjqc0UVzvrpOx4XoeJDT5GGMKykJQSizh3SeuDGZ6/4LLHJJ6N569U'
            'tqbYJl6UuHMg9jridCKKalMMsQuKi37rBY8rstlzT+dB+0AG3ZSfAiObnRVGYLNNCvzErHqZ9qCZxIYMmI6SKcLlGmA2qfVy'
            'Usm0PhNiiUo1CFZYxQNV60S1yTrFetvq5TS20vIaCMyWBym6dUzhQuB1+/x3bjvRZZFMT/N45rd33dY+qC3KSMLt2cywBbNB'
            'bjOAMfUmLDeymY+GhG94wkZUa9W4YTVR4bRuU1nWRs6NGOZ8tbkwN5V/vomOy7vySNH6t8dynnxDOP27No5dXgUrszgePrXm'
            '48oJXVGf5lmSZiaMjaZNcja9FQCmyagbU5vaG1GANGZS98aHzbGRFhe5aLnwEWNMw5zM841sODGP4oqFZDOYZ68PY3Al/+5f'
            'xIOzy6B1sYP4/z10mZfLsUhmygo9GWrPwzAmuxiB4bQmbW4ic7P7wMwYF+u8eI15m+y9MYUJP8MlTPJDpJiGQZqa5e5sk2CN'
            'Ojb+bKLMkHNEvom1bNWfK5X4+NGlnZ7rruq6htGXtrv8PrndcuGDWIcdlHoQGEi2yc8m6nAAyczMjNmN5AarQKpwESWa+Xg5'
            'LZmfo1jY8A2TpQ3NMsYPwxADQR2G55nsbWQ2sI+vjKjmIUpUv8dztfh9myK/uZFMaNpHIEVBPbpVPWi81LB2zANevaF7G2sY'
            'G+Jot5FuhCnFvyEtprshIRsKTctO6xQNFWOIDlc4plWwCVcTYmY3nHnH8b9RrThcMuWM6wAAAABJRU5ErkJggg=='
        ),
    },
    'arash_af8_label': {
        'shape': [13, 88, 3],
        'sha256': '4580f3524a7327018248444df9b764d95b4636f499d33aaf5f85df0cb088fa0d',
        'source': {'source_png': 'MA9-evidence/20261005-05DK-mainline-package/package/MA9-preview/debug/global_garage_segmented/d0da2974e8a44fb990e3d5f39ef23f35/segment-14/c814d3af5fa748f58792d6a0940ae7ba/frame-007.png',
                   'source_png_sha256': 'd0753a643389532f0428ff5d28075d6134dfbf0fec00684e4efd2c17b76ece3f',
                   'source_page': 'MA9-evidence/20261005-05DK-mainline-package/package/MA9-preview/debug/global_garage_segmented/d0da2974e8a44fb990e3d5f39ef23f35/segment-14/c814d3af5fa748f58792d6a0940ae7ba/frame-007.page.json',
                   'source_page_sha256': '3bac78f6a0e0d202aa404fc08b3256364a07e2b83fa9fac46d5a0f0ef5533c86',
                   'source_roi': [622, 355, 710, 368],
                   'source_scale': 1.0,
                   'template_sha256': '4580f3524a7327018248444df9b764d95b4636f499d33aaf5f85df0cb088fa0d',
                   'template_shape': [13, 88, 3],
                   'source_model_id': 'car_d7336c9c6f659088',
                   'source_model_title': 'Arash AF8 Falcon Edition',
                   'observed_brand_prefix': 'Arash',
                   'complete_model_label': 'AF8 Falcon Edition',
                   'review': '05DR new bound full label from old DK14 accepted page3/frame7; raw exact name plus independent '
                             'pixel C; visually reviewed; not preexisting AF8 navigation asset'},
        'png': (
            'iVBORw0KGgoAAAANSUhEUgAAAFgAAAANCAIAAACitD4nAAAHBElEQVRIx72XW2wNXRTHZ585pzet3i/0RrVFqy4N+ZqIhBAP'
            'HrxICPEgEolE4smTS+KFxJMHDxLiAW0kLom7uqREGkJLIih1rxbVulTv55yZ2d9vZp2Olsr38CVGTfesWXut//qv/96zq7TW'
            'xl+5HNvp6uhpbW5ra+k0Q6ahjEBA246j+QGCNrQSRxeP1g4Gx3CUoZRrcvA3xFe7j45he6+UrW1vjnYdZJbjBZCyTHfo/dfy'
            'W97G/vn5DEP9NSI8dEZkONrfM+RllpvWgiAGRyljNCD9e4Tx7b5F//Ja/+o47rM2gj875jh9fX2gSk5ODgaDw8PDvb29tm2H'
            'QqGJEycy4C0+SUlJEyZMME1TpvT09ITD4UAgwKzExMRoNDo4OBgXF4cboRgTKj4+3i3QMPr6eoeGhpSpkrzLsixScMc/JSWF'
            'ILwNedfAwAAp8JHmAoZEjBMSE8geiUT6+/t5xDMtLY2BTMTIK7GDh7FEIAtjApKFXLjFeRfIpSLgmbt375ZkeG/fvv3SpUuz'
            'Zs3KyMi4cuXKtm3bzp079+zZs5ycnJs3b+7du/f06dMtLS3l5eU4MOvbt29bt249fPhwY2MjLBQWFt6+fXvPnj0fP36cPXs2'
            '+Y4ePQp9+fn5ICPrzp07jxw5cvHiRRxKSkoePXq0a9eukydP3rlzJzs7GzQHDx78+vXrpEmTDhw40NnZSRCywML58+c3b958'
            '7dq1L1++kPrUqVM7duyor6+/detWZWUlDsePH6cHhw4d2r9//7Fjx16/fk15GAn14cMHkNfW1l6+fJl25ubm7tu3r729fcqU'
            'KdR49+7dmTNn0qqgLweIeP/+PfM/ffoESmBVVVWtX7+emZRE6DVr1lDqiRMn3r17Jw4i6i1btsybNw83uOjo6ADWmzdvqB8t'
            '0CgeHe+iQuybNm2iOU+ePMGTR0hfsWLFmTNnWltb4autrQ1yQUZG5o4sB41Yli1btnbt2smTJwMaWpcvX75kyZKrV6/SGIIg'
            'PYiArNLSUvCvXr2ahpOaOC9fvsS4YcMGPJ8+fTp//nzERTOoDgcmShUBSYY+gUIxdBs0KJPXIKYe7iROSEigpdgpjxw+RCoc'
            '8C54ISvVzpkzB+Lfvn0rDrEdQGt8mAjopUuXrlq1isYCHWYhETlQtqxKetXc3Eyu0ZuXrA5ZuQHvYsqMGTOkSaQTZ6iEKfQr'
            'fGGkLhx4JG9ZWRkZZY2ABDkQ0N9XY4rAgy5NnTqVBBQDaELQ+bNnz/7jXSiloaEBOsiampoqa54LxNg/f/5MbSIBgpAbcZF4'
            '3C0zPT2dTef79+9+EP/KysriDhLkOZoI0D9+/JgCVq5cSUn/c8+mrzU1Na9evQJDUVGRGGNEoJZ79+7BIp2Era6uLqpCohs3'
            'bmSZQQ2KRcM0sK6urru7G5RSBssBCtAbHX7w4AEbCqTQVYKQTLQmmqKNkAhTaBWJTps2TXgUVUOxQFywYMHz589fvHhRXV3t'
            'QwcYzVi3bh24ZZ8mFHOZyOPvhMqHwP2+sgsGTAAMDw2Hh8Ped8o1VlZUssvW1dbJZvfzq0ED8WbhcWctsczQPEJFbPQfCQEF'
            'gciHg7HMojZw5HoXmNgCYYq1l5eXxxg2MTY1NRGTsiEU/xs3bhDhx48f7DLEv3///oULF9gXi4uLwYcDodA226cULJ9UeIdf'
            'lEJAIEEuTKFENsK5c+eGgqGgGWRuDFLAlCMGxrhgXHZm9sOHD6/XX6c9acnpSXFJISOUnJBcXVXdOLkxYAVUVBlRI/bVQIoF'
            'BQUIr6KiAqpAwxpBqMClS1QOHegCHHSGpslnyeXbNGUKLeItsBYtWjR9+nSKpHt8roiMCvBnx8KNVUM0FITCMzMzZeXjv3Dh'
            'Qt6iLzKy+GkUnwPWtr9HMJH6iQM25EMu7Kw+0qUkp2CByvTU9GAgSOUFuQUhM5QUP6G8uCw/Oz/SF+nt7ktLSl9cs7gwpzhB'
            'JZbmlxZmFBVmFZXklRRmFplhU7mHMeV+NeTIQEoGwi5GFohAwQgO3lI5Rl+NIk78ZeN0z3KmKbsUAywMxMgs27vk0XeT/U8S'
            '4S+6wC4sj84uDcczFlbHHt2TZtRRARWwlGO551RlK20ZjmUry6Tb1pClw47SnGDMQFRZUWRg4uOeU5URtN1i1cBg5E+bivqj'
            'TXsDrf7k9V+X0ChsjrPA1djbWKP2rXrkYMj52/HGYW1Y7klcsxtEtWEb9qDtRLSKGOaAE7Dcqc6wdg/lHPFtRwI5vY6pgsGG'
            'pnb/K6q8vcTP7z5q327EdpqfwLTvrMYUaKgxPCr/IKtGfnmdZH+hQS4bI4yM8OLF9QYx5bk38RzJ4o1HoGqXCHdgKYhQtvuH'
            'jRHRLhd8haOGChsqYhmoBplElCsZJluuQtCR0WepYOhfzI6Saz8xg9wAAAAASUVORK5CYII='
        ),
    },
    'charger_redeye_1_brand': {
        'shape': [12, 33, 3],
        'sha256': '3d6de23cdba423a11551de3a200cf69825fd85b3b13dc919d090f2745c059fcd',
        'source': {'view_of': 'car_a578bd2790839920'},
        'png': (
            'iVBORw0KGgoAAAANSUhEUgAAACEAAAAMCAIAAABjtEPQAAACy0lEQVQ4y62Sy0sbURTG70wmxiQmPqIYaxQromiqYhsQWhCh'
            'a1etWrp221X/B/8B3XQnLtzpxo1LH0SiBAxaSUWR4gMl4ETz0mRmcvtzYkWXlR4CuXPuuef7vnM+RUophCjbIf41pGFlf+Z+'
            '/7Byv1SZkVKTwunQpKLQ026sCFVVNCpN00ylUtlsVrwgpLtU/FC6yRvpmKqoZcVDV1UB5uG+OeC8xzg7O5uZmdnf3xcvCilN'
            'adxYhVzZLKioECqpR4xvX4Mqf/l8fmdnZ3V19fDwsLq62ufzVVVVHR0dra+vX11dkfF4POl0emtr6/z83Ov1UsBgDw4Otre3'
            'dV33ev1e/6tULhBPmqYr3Pz6oy/4Pl0MRRNZfind0GwislQqFYvFrq6uycnJvb29YDDY1ta2uLg4NTUFg7u7u0gkMj8/PzIy'
            'Mjg4CJLf729oaED6xMQED+H09l1kdnb20+cv9fX1sVhMT2dLBo2lWRbaU9UsBvpzc3Ojo6N9fX1NTU2NjY1LS0vX19djY2N1'
            'dXWKokSj0c3NTQroBYymaQsLC1AcGhpCXKFQSCQSPOFQcZOQzzHIGoaRt4NPp9PJM7yQy+WAdzgcJGnH7e3tLRMjQ769vX1g'
            'YMDlcq2traFvfHw8FAotLy8DRr1lWupTDMUO1Q7x4D7x+PlYc2+cvzvlgCdPTk56e3vdbjdz293d3djYuLi4eOBdLj/TwWMm'
            '0N/f39HRAVMUIKunpyeTyaCJDKitra3hcJiFsW0GwhPOIHEGwLKsGzsqou97OsQzHcydOQwPD2OeeDx+eXnJ9FtaWvDC8fEx'
            '1E5PT2tqalg7vfAVpk8mk93d3dSsrKzgPQTBkg6dnZ0VrcxCgRp7np6eZnx4lAooQx/XYqfa2lrmTjWaUAM2m4c7V5ClzGcH'
            'TZCF0EAgAAm2yArTus5+v391KZVrWPNG/PeQ1pt2/Q/fpb6mVCKiLwAAAABJRU5ErkJggg=='
        ),
    },
    'charger_redeye_1_core': {
        'shape': [18, 91, 3],
        'sha256': '4df8b00bbba320954a8844656bbedac9a52005e93b7cc60178c522379199bc57',
        'source': {'view_of': 'car_a578bd2790839920'},
        'png': (
            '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'
        ),
    },
    'charger_redeye_1_outer': {
        'shape': [22, 95, 3],
        'sha256': '017af727d958c412295794c0c67195de9670cc0c83fc242dd50893dd3c0c82f5',
        'source': {'view_of': 'car_a578bd2790839920'},
        'png': (
            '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'
        ),
    },
    'corvette_halloween_label': {
        'shape': [12, 94, 3],
        'sha256': '8c658a8999cd978fd1bb3248e1b2ecc8c2709a3bc6323d640ab526042e70658a',
        'source': {'reference_png': 'MA9-evidence\\20261011-05HD-ha-ford-package\\package\\MA9-preview\\debug\\global_garage_raw_evidence\\2dbb51dc6c2e4f229f01a5243ff43012\\segment-46\\5be1831c28a4453d9cf60c47d4392811\\frame-005.png',
                   'reference_png_sha256': '3da18cf20afc156d766bdb78da6346a99980617e416c452dc83c098d75430a52',
                   'source_crop': [751, 572, 845, 584],
                   'template_shape': [12, 94, 3],
                   'template_sha256': '8c658a8999cd978fd1bb3248e1b2ecc8c2709a3bc6323d640ab526042e70658a',
                   'parts': {'GRAND_SPORT': [0, 38], 'HALLOWEEN_EDITION': [38, 94]},
                   'ink_body': [3, 5, 92, 9],
                   'source_model_id': 'car_555fe6f70f0fb8c4',
                   'source_model_title': 'Chevrolet Corvette Grand Sport Halloween Edition',
                   'complete_model_label': 'GRAND SPORT HALLOWEEN EDITION',
                   'observed_brand': 'CHEVROLET CORVETTE',
                   'review': 'HQ HD365 accepted natural name/A; IJ full-label confirmed; label pixels only no '
                             'grade/owned/job donor'},
        'png': (
            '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'
            'FcWJ65T/AmRBctbqSbuKAAAAAElFTkSuQmCC'
        ),
    },
    'countach_25th_label': {
        'shape': [11, 92, 3],
        'sha256': '45f13ac11f1150813216e550b015b439713f2eead2a72a3fa6a6a47b825efedd',
        'source': {'source_png': 'MA9-evidence/20261007-05DZ-raw-evidence-package/package-repaired/MA9-preview/debug/global_garage_raw_evidence/1a472539feb847de92b19b89aa8fcd99/segment-4/ae06cd82da2d4446b919c9180a9c6016/frame-007.png',
                   'source_png_sha256': 'b258d172dc8617ed37d68d8defebd07df15a663ac23beab10740a8ca41e59e66',
                   'source_roi': [907, 357, 999, 368],
                   'template_shape': [11, 92, 3],
                   'template_sha256': '45f13ac11f1150813216e550b015b439713f2eead2a72a3fa6a6a47b825efedd',
                   'source_model_id': 'car_a48957c910f5fc20',
                   'source_model_title': 'Lamborghini Countach 25th Anniversary',
                   'observed_brand_prefix': 'LAMBORGHINI',
                   'complete_model_label': 'COUNTACH 25TH ANNIVERSARY',
                   'review': '05EF EB0031 independently read complete model label; no brand/grade/photo pixels in template'},
        'png': (
            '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'
            'XPnulgAAAABJRU5ErkJggg=='
        ),
    },
    'dodge_logo': {
        'shape': [12, 50, 3],
        'sha256': '33b5ed6fff5114287f814b5c3f8f8384664f2c0a1c385a006fe00cb0dbdfc391',
        'source': {'source_png': 'MA9-evidence/20261004-05CP-mainline-package/package/MA9-preview/debug/global_garage_segmented/5ac6afaf73fb49299dbaffc3ac0277db/segment-6/46c8e23c7c9940029fe2b07cee57dab0/frame-011.png',
                   'source_png_sha256': 'd844b0012a9715e7f7972edbc379b385f06cf992b9f4a86d5c207cbc8c8c5c4b',
                   'source_page_sha256': '96935dc9c123063614c2bd8e8b49bbf622d5df367b0bc332ecd98af46ec95317',
                   'source_roi': [769, 462, 819, 474],
                   'bgr_sha256': '33b5ed6fff5114287f814b5c3f8f8384664f2c0a1c385a006fe00cb0dbdfc391',
                   'shape': [12, 50, 3],
                   'source_identity': 'Dodge Challenger 392 Hemi Scat Pack',
                   'source_identity_basis': 'fuzzy_full_name+ocr_badge; confirmed old CP input, not current failing frame'},
        'png': (
            'iVBORw0KGgoAAAANSUhEUgAAADIAAAAMCAIAAACvLXk7AAAEl0lEQVQ4y1VVy24cVRC9dV/dM5mHPePECRZWwEFgESVKgEgg'
            'doQVCJb8QCTyO3wDGzagSIgF4gOQkMDOIjJOAiYoWPhBPPZ4pt19H8W5d+wQbGvcfbu66tSpU2dIfPSFIJF+pMRFusQnyfSr'
            'iFmEyILyIyKtJAvh0wnN/hBjjBYsXOCIaCEQQ4oQgyihVDqRwhgVWBitcOE9uxA14qQMIbrgrdFlafF2eiWD0ULJGZB0T4IT'
            'goRJaRliChMqIZ5hEsQB6XFCkhEjpUVNogaY0iElSIqcD1HmdOk9fEpWymoVo2CptaX6xJ1EJGOrdadlQ6RxHRDPQorMC2CZ'
            'U0zpPnNCCVMUIkqZQxNOgxNmHzPKzCpQoktmduhSoh8ySgJ54zlm4lM6AkNa44FO96Cqdlxafa4tfaZWCA5CMYnCytxACuP/'
            'sZWLZUwJNWbHGa5MPBG4yTwR6Mz9pxrA24AYJKIEXRvtYowyvTfLVqCbVI0Kbedko9mfGIvBXTC+VnI7mMC569k8EtNJJDjT'
            '1pi2AQ6Uyt2RPInkAjKiUQZmoxSeHnu8IwrFqANNWCNB+tRjDhCSKBWDqMIgaQYK/FIWGsJDOWmkWOZnn25+v1cONy5eX97Z'
            'XPKH9y9dfdpfqZqkUxQOnhOcNBuwRfrVof3wMh1VjpVG0onjjWe8M5WvDehyj4EDvNaRHo7EyMs3e81LHRUAkMS09k+Oaf1A'
            'DSzfHIaW9KVm9O2ZjoLuWu7aRJ3FTkzH559svDzeNfrc/NZPVx/+eP/q+5vFfLswvbYNDMEAQIPpP+dZd7QbUv371PxxDGLk'
            'jQvi4+XweFJeavn9Rv6yGyCbS21xezh9EgcDntSVWJ/0Ks+r3frdHmL6t/qV1GbXm66JXfJa8rzgBT4E//uqP1+Nhn9utiaj'
            'jaUb3YP9t377+deLr399+YPjxUVXuUIpF+moDsq2FrpJmqALm0HLn395c24cSddpziRs+6+62J6qpa64Uo4n1QlEDdEcyd5e'
            'aK0UR+04dUJl06Bd7m1My8UyXikrHWsspUpil1HZIla+bhaq0dtba6XzW69c7zx6tLq1/viNd765/skDHggjuqWsfcR6eSEa'
            'KB8TcHHSoCCTvnMPqSDbEGerkdQPU0FdT7P9TOPG3ukkneRPSQKUPSK5nXhhXU6jEdyxchimn63du7b3+MHqe97YW2s//N09'
            '/9XtO9vDJfBRAVGI/baaBm5ZwqxHdRw3XCqyGlt991ukw+bPzHDmBQlT1u3MRVTeO/TgsrfONpTPrO4Uzuwiw4XQC4oDHa8d'
            'b48d73QXz4uqX4/H7d7B0goyYwkgpYOJL40cdNRu5RbOmSMfn05DS1PaXnX3O8DBzsS8mvCYbAFYCfZnrm0MTEs4QD9DwHQK'
            '5BQZSJPPYeFf5pFosVuUmvZBiNL9joWloK+5th5N3LjyIXkLwcMWOvqfE1dYVQuBNpLkIyU3Sw4GwWPfpYI/JZ+Q2Utwnn3c'
            '4cskGxyL/8q/ACs74ZldcfbgQHQQaN6q+Z4eO+WFsmBdxsMqyTPpGt5CVEX5rKFhpzz0vlfKi0ZOvPgXORQ3bePYCV4AAAAA'
            'SUVORK5CYII='
        ),
    },
    'ds_etense_label': {
        'shape': [12, 92, 3],
        'sha256': '4eebd02aacbee0d7219d453badf67908ffbdca7118e61d9c928c98dca350651a',
        'source': {'source_png': 'captures/多人游戏_选车_黄金_DS Automobiles DS E-Tense Performance完整可见_仅拥有开启.png',
                   'source_png_sha256': '35868722fd934fc2a0a03de89c941b0120fa9e04f375b24bb8ac0b76dbbb24be',
                   'source_roi': [605, 582, 710, 596],
                   'reviewed_name_asset': 'assets/resource/image/navigation/loop/car_3ac6edf946988969_list.png',
                   'reviewed_name_asset_sha256': '59c1facc450568f0e93b2837021dc965239813fe49bf85d7e0a2751f686738ae',
                   'source_scale': 0.8807947019867549,
                   'template_sha256': '4eebd02aacbee0d7219d453badf67908ffbdca7118e61d9c928c98dca350651a',
                   'template_shape': [12, 92, 3],
                   'source_model_id': 'car_3ac6edf946988969',
                   'source_model_title': 'DS Automobiles DS E-Tense Performance',
                   'observed_brand_prefix': 'DS Automobiles',
                   'complete_model_label': 'DS E-Tense Performance',
                   'review': 'tools/prepare_multiplayer_loop.py:CROPS and '
                             'data/generated/multiplayer_loop_manifest.json:list_template_checks'},
        'png': (
            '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'
        ),
    },
    'ford_gt_mkii_label': {
        'shape': [26, 55, 3],
        'sha256': 'af39309ed682978c8c4cac153d210ea2fa3a165e72aa7835eb181e660587293d',
        'source': {'reference': 'MA9-evidence\\20261013-05II-cumulative333-user-acceptance\\input\\live-labels\\Ford-GT-MK-II.png',
                   'reference_sha256': '3a7e4cb67f825bc083db85f012f0dbff622b03c3b26898be3618da3ed2b8eea8',
                   'source_roi': [1195, 833, 1278, 872],
                   'template_shape': [26, 55, 3],
                   'template_sha256': 'af39309ed682978c8c4cac153d210ea2fa3a165e72aa7835eb181e660587293d',
                   'scale': '2/3 INTER_AREA',
                   'full_brand_and_model_reference': True,
                   'source_model_id': 'car_114f5f6bcdbf2ae1',
                   'source_model_title': 'Ford GT MK II',
                   'complete_label': 'FORD / GT MK II',
                   'reference_role': 'label_pixels_only_no_grade_owned_or_capture_job'},
        'png': (
            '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'
        ),
    },
    'ford_logo': {
        'shape': [14, 35, 3],
        'sha256': '84f2f95b357c6230e6ee495fa5765b7ee26e34ae9316ce216f536b130979f0de',
        'source': {'source_png': 'MA9-evidence/20261011-05GU-name-recovery-package/package/MA9-preview/debug/global_garage_raw_evidence/07e3b115383a4c768c7581533fa5379b/segment-20/179b95c1ed724203a0516f337974cef9/frame-004.png',
                   'source_png_sha256': '2b5f7ca8ee1f93e8d0cec71937e620aa764f9fc62a5722f943194a259cd8a643',
                   'source_scan_id': 'b295628bf4a14e9da868fe63f50054f8',
                   'source_native_job_id': 100003256,
                   'source_session_id': '179b95c1ed724203a0516f337974cef9',
                   'source_observation_id': 'frame-0156:c3',
                   'source_roi': [451, 463, 486, 477],
                   'bgr_sha256': '84f2f95b357c6230e6ee495fa5765b7ee26e34ae9316ce216f536b130979f0de',
                   'shape': [14, 35, 3],
                   'source_identity': 'Ford GT',
                   'source_identity_basis': 'existing_parser:exact_static_name_with_pixel_coverage',
                   'role': 'brand_pixels_only_not_current_scan_support'},
        'png': (
            'iVBORw0KGgoAAAANSUhEUgAAACMAAAAOCAIAAAAqiTLmAAAEiElEQVQ4y11Uy28bRRifnceud/2OnY1rx42TtG7TNk1LJVqB'
            'VPFQqx5QLxxAXEDizB2J/4ErF44cQEJCqpCgRahSq1IVFZrShsYhr8ZxYsfr2Gt7dz37mGG826KKWe3szM583/f7fvP7Rvrs'
            '7DeAA2ncgGgSeHUAo3E0Fy+S4Iv18ctBOAl3io6/sBp/4HgEoi50BCWMJBxOAQxtIkcvYkEgdkRxAolRyByJuoCPgO9KgYt8'
            'FjqUuIQCSICkIKRKOM6JIuEYJ1i45GNzhCCSAIYQRlgi/DCEE8IFDPIepA1icYWl00pej1eKOR8Gpkct7h8G9sj3fAawBFNY'
            '0TBOK0oax5jFn9fN/UaXuTzF5Cmo6TCOAMRjQiLyQvhc4q6AHwu2Yj0TjY5WUovHs/eeN2tGV4da0RsiCAPG/SAY2K5FPeoH'
            'AmKH2AKyQhBGcOC4LWpbGpubz54/NtExnJu1nUwQExsQeEk0B7ytjFYV48xrejWfv/tP/bd+e7XWN4a0kFTPzunVUo4zrsh4'
            '6LirdWNlx6gf9Gzq85BiPR33A9boDCBARJIZ61rUlRN48rQ2k85KX1z6MTpcU3b2MoPYaZTJqj8tr3eHI8f1PY8RDD+4fKo8'
            'mbpxfy0Q1n1nOp+6WC0xl6ZSicpUiijiQYzxznB048HanSc7jIUexxkAhMNcCcYiG/HTQnS/NNRm8Hq329xqNA4HAh0IIcQI'
            'XpyZ3O0MpjLxiZR6f2V3oTzZ7jsHhr3dbnqMQcizKSJoFLyZNmU8NBN6gvBEKdsy7cOBA7xAEIst6G1mTFKR/jaM5c0mB/9J'
            'O4zFeWfgvL1UOVXRa/XOx1dyCVVp9oYKxE+edzpDByBQ74dbRS48IlLCEjo/X/jkypmvby2PI3GOMcTDmJU+pjxtHTzbM/4X'
            'RouRpKb88mjrWdNMxWPHC5lyLvnr0x2hgpXdjixDTcGLx3QKgeCg2xu2e4PiRPJIJmnb/oeXFx6uNbdb3XGpMYaFO0qC6WLy'
            '5vrGWLOvND2tXbswL074ztOd1dbgQvXIWwul7+6tCtzHixkB6aN3Tu0ag4WjucV53eg7hmk93myJEzVM592zlYOedevhZs+i'
            'kTeIMNZYbK9pzRbSBKOXN4LIjR/V00uzU/V2n3E+m0teOV1e2Tjom/blE0d29w+p7y7O5TVVFHBQzGqPt/YFP+9drD7cNiw/'
            'yCTI7eU1mQQygoCNK1RUL5rwNH9LemNhemlW1xQS3SvhsfJSLnH9UvX6xern77+uYvTt7WfnKpOFrNa36Lk5/dFG86A3zGfU'
            'r37+UwiM+sxnXPRvLkwvbzQcSk+Wc0JQkTd0de5TDJASkEPJmSln5ASRCbJsz/dBEHBVIefnp2YLma2m+f3d2sjz50tZYZZU'
            'FXHRCFaLuaTQ2w/3a39tt6kXlPOprCbnEjGHev2R93ut0bVdAZwgKH159YEUCr8P3DVyqC2RIEV7Zr83pH+s71veKJtURXqd'
            'wShgUa48qcpCKaKw/IDLMnI9sTJewhil44qYxQhSCW51LVFkM4X0yVJ+ROm/d20/Qd/NPToAAAAASUVORK5CYII='
        ),
    },
    'formula_e_gen3_evo_1_core': {
        'shape': [9, 94, 3],
        'sha256': 'ed06b2e542372922e0d279d5e3cda309e3c53c1aa89e36699cf33c798060bc44',
        'source': {'view_of': 'car_00bbb8ac1279e6f9'},
        'png': (
            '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'
        ),
    },
    'formula_e_gen3_evo_1_outer': {
        'shape': [13, 98, 3],
        'sha256': '54237255427ca68e82dd25f409df91a5bbe8401978cd68189a42aa793b3e78ee',
        'source': {'view_of': 'car_00bbb8ac1279e6f9'},
        'png': (
            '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'
            'OHEC88IJ5CAmYjt79mwsFu3pQZChVAvoAjQbek91N8ZChFl4XKtolnYawiwWdjbWJrs7w71dkSDdT6dIg76VjJbCdKu71UpE'
            '8sTMDvZ46aZCe2Mhc9JpjW4nwp90a46Ys3joSu4d1YNUC4jTytc1euQEe0z+lY0fKlP6Czt6zBf9bfdUHbfl157bOEfJjkM8'
            'ExVPWZWQspB7JcKwb1QJJIIj6OSFsii0IjSlbZGosz9eUXG1wwaCNHZWXjDucn58bvqrCPiHmt+EiR7Lih/FVjmWMMnNRA9o'
            'eohqBtV06p+MxaFJDtb78tEo0ZQQfU1JlOZhANwVhyvxzjSwidiUWIQCL4u6puAXNynB6QRDJmWmhAln1qqCiQoFeZA/vA1B'
            'LoM21sb+xjk7hg6XZ2Lti+SOLDI9BOCQE1RdxeqY/BJsTugRuYQJdzcJE45FmlG7esl7R+2pzUvrFzMZnJhL3C18zI8oUf8o'
            'Ke57nvrFEY1K4ohMxTlMogPGMXlpY668DcLE8a9I4rqoUmHq1Pp/kVzId2xZGoUAAAAASUVORK5CYII='
        ),
    },
    'formula_e_gen3_evo_2_core': {
        'shape': [10, 94, 3],
        'sha256': 'e4178998e216cc4f450de7c32b341b3074052b70e10d4503cbfce148e2d6e672',
        'source': {'view_of': 'car_00bbb8ac1279e6f9'},
        'png': (
            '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'
            '8HSAWmPnvN8B78Q0C6dWFQMAAAAASUVORK5CYII='
        ),
    },
    'formula_e_gen3_evo_2_outer': {
        'shape': [14, 98, 3],
        'sha256': 'dfa123937626276d785710add03c0791e643acd4237709c326c07fd500ffb3bc',
        'source': {'view_of': 'car_00bbb8ac1279e6f9'},
        'png': (
            'iVBORw0KGgoAAAANSUhEUgAAAGIAAAAOCAIAAABb8V54AAAIRUlEQVRYw8WXWW9UyRXHq+69vdDtNm68YoOXAQYRcAYSIkUi'
            '4SV5A80Tb/MtJt8mXyFBkSAECRihQFjMYpvBxsYY22AzbbsbL+22e7lL5VdVt9uOEkV5Crdvl2o5p+qc//lX3VPy08qKkFL8'
            'Xx/lV8uFydu8tXLR8Tylooh/qMygEI4rRGxSpIRq6UnqUkSmh36e0LGjunSYIdZSWk5FSkbxhM2FeSM9Kuxru+SBHuaUqlHb'
            're1sNqoV1o8MOp74Ao/00rnec7+PwvDj2F/8xp62TkptdiQMEjFKymCEtxYj7YNxLFJ2kE4aMnYZUIBAxs5rd8U+OhYFrRPZ'
            'ttwfssCJfYQTqZwKVRiEvl+LouhLwUSAnFSua/g330nHW37x13q5FJmYS0dzgFfI2EmLlHGKfqkCiZjmEQLaZylazDDeWodb'
            'bmvUpAEoasqZisHQcE2IA3Sl6ug4YV5bXibSe9ul+l5ZheGXgan19I3+TrrJ4tyzoGHi5libHcMT66A121ApckTMF7NL4j0q'
            'VbzLDBZyH6YY39aeivb3miVdk2XyIOdsFPmpMPIb1ZU3z+uVbXnwbArM4zgcF16j0ZBSuq6L9ZRhGCYSCXqoIEOPp88U5fu+'
            'FUCdEi36EaCJvFVHBknqtmSUodA8VIJGdXdzTUSB76Ob0LpKYYOj5Q04HDnaEi8069oDBF06vURCGeHQmB0EIe4FfkCZTKR0'
            'PfDZO64xyVBQsiJs5UeP53rGKk6gyHrhunoSSoQxhqWWJh5O/fAn9w/ff29hQu7t27e3bt36/PlzR0fHjRs35ufnkZ6cnMSm'
            '169fd3Z2JpNJOu/du8d8NHd2du7fvz8+Pr63t7ewsJBKpW7evMk8d+7cQT6XyyGzurp6+/btV69eYRa6KD548KC7u/vNmzdU'
            'urq63s0vvHw1nch0/GNsouvo4IMnL17NzG/t+clsvri1u7K2MTY+tb5Zacv3TE7PqUSmXA0Kpe1nE1NrGzvd/UN7vsh3979d'
            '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'
            'BJUAAAAASUVORK5CYII='
        ),
    },
    'mustang_rtr_label': {
        'shape': [7, 94, 3],
        'sha256': 'fd9ad07e0ef60b089d6ccfa180d49579e1bcb3d3ef9f2b6bb0b4eee6ac8806f6',
        'source': {'source_png': 'MA9-evidence/20261012-05IE-rtr-native-reference/input/RTR-garage-native-01.png',
                   'source_png_sha256': '7b5a2f9652ec7129d1cf86dc4d5e2cf49e93d3635fb5d4f8e6682e3a0b1a6256',
                   'native_size': [1920, 1080],
                   'source_roi': [1083, 864, 1224, 874],
                   'scale': '2/3 native gallery to1280x720',
                   'interpolation': 'INTER_AREA',
                   'template_shape': [7, 94, 3],
                   'template_sha256': 'fd9ad07e0ef60b089d6ccfa180d49579e1bcb3d3ef9f2b6bb0b4eee6ac8806f6',
                   'source_model_id': 'car_034bc4bec211f3f7',
                   'source_model_title': 'Ford Mustang RTR Spec 5 10th Anniv.',
                   'observed_brand_prefix': 'FORD',
                   'complete_model_label': 'MUSTANG RTR SPEC 5 10TH ANNIV.',
                   'suffix_start_x': 38,
                   'version_parts': {'5': [54, 60], '10TH': [59, 74], 'ANNIV': [73, 92]},
                   'review': 'user-provided original full screenshot; complete label visually verified; reference supplies '
                             'no current grade, owned or capturejob'},
        'png': (
            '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'
        ),
    },
    'mustang_rtr_saved_label': {
        'shape': [7, 94, 3],
        'sha256': '3cec5b9d504ed5e72ef33f25df2cbdac286325adf85f1c691c315df08581286b',
        'source': {'source_png': 'MA9-evidence\\20261011-05GU-name-recovery-package\\package\\MA9-preview\\debug\\global_garage_raw_evidence\\07e3b115383a4c768c7581533fa5379b\\segment-21\\a7930cc727904eb1ad07814459902fab\\frame-003.png',
                   'source_png_sha256': '460e8080d28e3edcbe2d91c4902c945bad790a63df8e598f6acd88f434801bdd',
                   'source_roi': [369, 576, 463, 583],
                   'template_shape': [7, 94, 3],
                   'template_sha256': '3cec5b9d504ed5e72ef33f25df2cbdac286325adf85f1c691c315df08581286b',
                   'reference_source': 'old passed KB/GU163 complete label observed by original RTR image contract',
                   'reference_role': 'label pixels only; no current grade owned or source-job donation'},
        'png': (
            'iVBORw0KGgoAAAANSUhEUgAAAF4AAAAHCAIAAAAOMW0GAAAExElEQVQ4y5WU2U4jVxCGe/PO5gVjQzB7QAgSbmCEknkCHodn'
            '4gqJC24GESwugBGLRAAJBAQP+25jY+Pudne7Tz67pVGUSInSwKH6nKq//vqrTsv39/f5fN6yrI6OjlKp1N7eLkmSoijlcrm1'
            'tfXl5aVer8disbe3N13X0+l0IBB4f3+Px+O2bQshfD6faZqEPD8/g5BIJDRNAwdYXsEpFov4BINBNkOhUCaTAcEwjMfHR1mW'
            'U6nUzc0NUJ2dnbwC0tLSgk1eMLu6uiKRiOu6ZOQUPqqqkpRwv9+P8fT0VK1WAQH84+Ojra2NWNJhk4tE1PX6+orNUaFQYCUW'
            'QIpiEwNiIADLEVHhcBj+pD4+OFPn5+c3NjZ2d3fhtLq6Sm2IUqvVdnZ2CGAf6jAD5fj4mMJgv7y8jFgPDw97e3tEnZ+fk/5b'
            '8/GKIQTn29tbcpydnTmOc3d3d3R0dHl5mUwmUT+Xy21vb19cXMBjZWUFcU9PTwFhv6enB6VOTk5oBqRpBuKSEYS+vj4UgcDS'
            '0hKVELW5uYmIlEepW1tbIJOLfoBG5XCjAQsLC4gYjUYXFxdZIUnbDg4OCCEWQBiiF1QZEUJQFjuRjGlewykGUbC9/hAGFVji'
            'PTk52d3djZyUSh/YIR/oiHV1dQVFEjBEZMWGECDURruQeGRkhBCOiAKZI6r1Vno4MTFBIHrRalZsaDECAEJmYGCAknCmT6yk'
            '814RArdKpYI0YI6NjcEW1ThiTvOv+ZpZu7+7R1Ov2twfuUxvplQsPT48rnxZoam0fO23tepHlT4lE8m6U39+es6uZT//+lkb'
            '0CRXatwbbg7/yAQP5BwaGkIXSHiXBZYzMzOHh4f0UGs+jBy8BwcHQSdqeHiYnlOnF0UrGGyvDEqFKNV6gTgQC11koqv9/f3T'
            '09P7+/uIy1Csr6+jBeqjApp69zTcfLx7BI3e3l7U5Aj1mU0cOAIZ6QHEoP+shMPBsR1ZyMIRfsX/8+SUX/XrZT2TzlRLuq07'
            'qqv29/QXn0pGyZQduS3QXngofF3/KkxhV2xhSsJo/DamBiHHx8fpOczIB4Pr62tGi54w81DxuOKAZAhBi/jusD86OsqOv/lA'
            'CDelqTWes7OzTA1EKYw+M+pMH9PuVc6cIgpXD380mpuboyvZbJY7BQf8OQUQaRCF6fA+TGQBHAPRI+GIoiqAF/KFRDzhU32p'
            'zlRQDaaT6WhHVLbkoBI03k277EwNT70VilJFGeocmfjhp7vr25gWi/0Yt0w7qPGlCccdX9RKzA78wvr7l8NPM5+UuioJSeZq'
            'QBQ2lApvcnujQXn0nFOKZ3x4RSm4smIzz3jCjFOKoUK+iNTPXFAAwgGFiJ7c3qcOT6aJqtjkFWQQ8EcO8JGJpIDgQKuwUZCL'
            'RgruC0qRgsGhQ4AgOoaqqLhxfVJdqZZwC1epLdzK7fBpvo9iNRQIyUKpvFUCWtAoVwOy36pZASWgl6qKojJQqqQKV4RDEVFz'
            'Td0wKkZHa1Sv6tH2mOLKjR5cf8s1/kn//vzX+f9+5Cak/Hds0fz5R175L3/fPb2PQuNxJdlt7tSEVG/uWy7FS7bkGq5kSbIl'
            'FLMuO66wJJf7gqctJEs0PDHMuqJqghC+InYdZo3RF9KfgRhhJ0bladkAAAAASUVORK5CYII='
        ),
    },
    'praga_r1_photo': {
        'shape': [50, 90, 3],
        'sha256': '33e3b23b6cd06ab3849df30da1c577679bf6ffed5c3d9d1c7af26b506d659e21',
        'source': {'source_png': 'MA9-evidence/20261004-05CP-mainline-package/package/MA9-preview/debug/global_garage_segmented/5ac6afaf73fb49299dbaffc3ac0277db/segment-4/41ce08abe6ce4c56848749b2f0104556/frame-012.png',
                   'source_png_sha256': '1948f650bd73d924ba6cc87c0f8839c7d7eda5fca0eb978b1fab13c562c55f87',
                   'source_page': 'MA9-evidence/20261004-05CP-mainline-package/package/MA9-preview/debug/global_garage_segmented/5ac6afaf73fb49299dbaffc3ac0277db/segment-4/41ce08abe6ce4c56848749b2f0104556/frame-012.page.json',
                   'source_page_sha256': 'e2b85db8d54fb19cc2a463a975f6ede6031b752c3281c2fcf0378bfe00a9e361',
                   'source_roi': [887, 480, 977, 530],
                   'template_bgr_sha256': '33e3b23b6cd06ab3849df30da1c577679bf6ffed5c3d9d1c7af26b506d659e21',
                   'template_shape': [50, 90, 3],
                   'source_model_id': 'car_bf0b9d4a4fcaaaa0',
                   'source_model_title': 'Praga R1',
                   'accepted_source_bridge': {'segment_number': 5,
                                              'confirmed': True,
                                              'anchors': [{'vehicle_id': 'car_1dc72a284bbae843',
                                                           'reference_card': [185, 441, 398, 199],
                                                           'current_card': [185, 441, 398, 199]},
                                                          {'vehicle_id': 'car_a48957c910f5fc20',
                                                           'reference_card': [599, 225, 399, 198],
                                                           'current_card': [599, 225, 399, 198]},
                                                          {'vehicle_id': 'car_a6143c5995d3b2e0',
                                                           'reference_card': [185, 225, 399, 198],
                                                           'current_card': [185, 225, 399, 198]},
                                                          {'vehicle_id': 'car_bf0b9d4a4fcaaaa0',
                                                           'reference_card': [599, 441, 399, 199],
                                                           'current_card': [599, 441, 399, 199]}]},
                   'source_identity_basis': 'exact_short_model_with_brand_corroboration'},
        'png': (
            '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'
            'AElFTkSuQmCC'
        ),
    },
    'saleen_s1_photo': {
        'shape': [52, 96, 3],
        'sha256': '4a1d91cd3fb2b4fa9c17f2d39353189e0e2b33472ec7370ff4e8255b5d619771',
        'source': {'source_png': 'captures/多人游戏_选车_白银_Saleen S1完整可见_仅拥有关闭.png',
                   'source_png_sha256': '564eb46d58dd59bf0b502da52579c5d34eb9f20cb71357541526eca96142cace',
                   'source_roi': [199, 478, 308, 537],
                   'source_scale': 0.8807947019867549,
                   'template_bgr_sha256': '4a1d91cd3fb2b4fa9c17f2d39353189e0e2b33472ec7370ff4e8255b5d619771',
                   'template_shape': [52, 96, 3],
                   'reviewed_name_asset': 'assets/resource/image/navigation/loop/car_9a2a3be9e7c943c0_list.png',
                   'reviewed_name_asset_sha256': 'b376c7f09ad45853489b9161d3611f4e415fa79b62c69eb1058a337929953f70',
                   'source_name_roi': [190, 557, 244, 598],
                   'source_name_asset_pixel_equal': True,
                   'source_model_id': 'car_9a2a3be9e7c943c0',
                   'source_model_title': 'Saleen S1',
                   'review': 'data/generated/multiplayer_loop_manifest.json/variants/白银/list_template_checks/Saleen S1',
                   'review_sha256': '7c121b27351913e24c0113480c7d06f6cf2864df8f8dee8e543cd0300fab786a'},
        'png': (
            'iVBORw0KGgoAAAANSUhEUgAAAGAAAAA0CAIAAAD65aqOAAAgAElEQVRo3mV7R68k2ZXedeHSP1vPlOlq382h6FrEOA2IgUYa'
            'QdBGAgRIGwH6G1rNr9BW0ErAaCFtBAwXIgmJw+FMk9PeVJd71a+eTRuZ4a/Rd27EqyqOElnxsjIjI+4995zvfN+5J/lf/scz'
            'vZZCcSH44ECI0JUza0oRj1mzYbbmMmBc4gXjnI9fk3iRX7hg4AZHnDFeTrlrOE4wmcN/6S064A8TAq/xj7VvcuaccP49+g89'
            'Baf7BpzODJiSTigncDvlOMfJjbVlkz6vLr6xmynTua1KXWXTzdWVLi4dy1RkVS9MtnrRCF+Kg2h7cKufbMdhX6melJGUinPl'
            'B8Uc+50DRiAUkyGzWmD8zIn2gVHjQ6eFrniTM1NjgEyqUAwPZDJWKmHV2tiEix6PhrxsWKMZTEYjthJfHR1KnbPqyoUx6+/w'
            'esOS+6KYGVyxLBxvbcNbM7XPzhb+bcGE696kF5Zxw3ijTcHqXNaNFZZjOAEG6dZ1ejV9uLz6Rs8f19NHTbY0plGMJbALd184'
            '9tTaFOvomJX0wEeRCEfxpJ9sDYIenqN4eLR9e7z1epzsJSqOAsxKCawkE+0omWYSs1NkEWsF1o7jyIUUEgcuuT/X8v/2b6dC'
            'srDHVSCc5qZy+K4KcBlmG+YMrQH5gMN6s2jAneW6oJWH+Z124dB/BfPVgvMb73nVOvi/YJ3lhGPCMFNpuynyU5ud2vKyyE7y'
            'xWOWLy13myhcBapk7Lop03ypi1TZBu8XjM2NWRjL/K02ztWdK9ADs/J/HR74I/1TCdmP+qPR3iAa3R8e3tl5fdjfHyW7vWgn'
            'UDH5rR8sDCQD8iB4AMcRtpEK5nFG6JI3Jed/+e8XtODe6bqV90dx4ww3fsFgVt4NyH+jm7nDK7+KojMNs+wfuA+da60pXD3N'
            'N0+qqw95Ncs3z9zmzJii4OVFVTwoSkw7VWouZYH5+7m2X8ULy1jjbOMtgEu6l8bpHrgTrTynj6x/tAZD1CghRkEy7g23BtuI'
            'weN47/bweLj9ZhSNlOzhcxlQDJFzGYHZCIaZCGasrq2pmIp60tQ0zW4uNxEhuvl2CII/MIH/xPEuitonGQh+Ccv7N53onAhm'
            'sv482zRLu3yol1+Z6SfV8oFbfB05XUs5jaOzJP6qbE5184zzyptRuBsY4zeT7xZDStdCCCLCGmteWKc1BOfdirTma70JZ8Ks'
            'c7NZVtnpeirlo20V3Bkf7I7ubPcObw2OdwcHUf9AxTGXus4Wtioi3ShT17raADhkoJKRqjcO0Mv8dFpvFQSg/JVgoTF60GW8'
            '/ahzUDxpTcnmojOcaAGZWedKW02b5VfN7CN+/VGYX4gq7WNRknAW9D5Pki+FvGbu2rh6GI6UKoqirr2X+Llx9g8f3sW7mb/6'
            'ojWEMUYp5ZODwEfGmVcdDB5lta6b5lzU0+qkd/3tQMWHQe/7o1u3J3ecTBxv1vVsUa3rpooAeMwumYujSEUDrL5t1shTguYl'
            'uviQLfB4k/mlcWQCAld85KOeQqtFMm+oNtw6Azmjc736bZL9/W5vHd+LRfxj1VS8zB3WXqgtJQdc3EvXHz15+tvHj3MfQSJJ'
            'dnd3m6ZZLBatpdiLnNhawTnevbCvWoe9eJO5KIzwuixLbXRrGvIvP1ifn5w2cD6zb+37otgVq63sQl59AvNlTJyF0UyJa21E'
            '3bzL7TtFyY3hv/yLCt5qSkrqpm5Xhq4lO6hx5LzkUU6SgWgVgfL0ZgeGPhjpBHzB+cC0Tfk8W/6vcKcYHkxiyYdKJjgdlIEG'
            '7QAS3Yo3tlhn6fV0vZw/PT35sKy/Kuu8qqsoyjBiTBIB0jRGG4Ie3nkNRY1u/n8DMQ+FvSSJw7CChYoiYGzM+Qi5j7Mtxm4z'
            'd8D4NmcJRu0wdu7XlfIpLopnbazE2JzJDY2PVgE48dd/0bRGQbZtMuI7nYH4i9hn3kYO0C597CnvOGQRRZ4mvKU4IQSeTZk/'
            'ubz42XRnUQ8TK3hgbVIUE+b2FL8l2SSQGITTmjUNUqQfJ7mG1rpo9Hw2Oz87O1kuvl5vnjR6EUaltbl1RUMPjBo3wJnkHR0e'
            '0VBD5HhaRJcwvhWoXSmHxoS4L3N3GDtkLCbywAHENFJwPvzDKMjEThjDyqKuygp0w9jaWUCh4Qw3Q66FyyoiJx5cwH1gTpMh'
            'C/t4l13ClsoTORgIzgIuJ7lq6ZxknZnIUpipM7ZJs6fnm59n+8vo3t1+HNd1lW42T9drV9dxXW5n6fcG8ZvDQc+5LsuBKRgn'
            'mZOcxRHfPtp7a2/i1uvZKn12PXt2cXkp3APnLlRwyV1alMa6ypjIwSlgDgYfwfE2Z68JFjMOAw2cGTRmBEbiMxJlbOQWKaIo'
            'iIPAcobYo/WwLs9BOyuDhalqLADchzxGSB2EcCfDhBZGUIRwH0EeeERCEYQXVnfJnubvfQS2kHgBYykHBtTS6xaJuLAU3Mzk'
            '5dm0+ay+G44O3mNBCDevrSvrhiIyjjfWzpxcrorxaHwXnIz8yMBdOdgN8973Imz68VYvGW9vvbe3O09XF+lyVtVPnVlori2r'
            '4CBabzM24eQaWJo+40O8EG3+8HQPFlFSKRGGMggCvAuX21TNJq/SrKxqepRVpeERSpkXrIFeeEtYpxzChfCYWL0SXc7wQEP+'
            'AsriGg+3sAv8Rd0cA7xgL9zHcT8rimBTVYtF9iU/bCa3b1sukJJ8WDQAA9eGhjGDJLkt2BD3AKwYQ2DkWt5wk9DbuPd4IqIw'
            '2N/ZHQ+36/06y76/2VijcbN6nVbnF4iLVsXA1R0lDR5EQZhAXsDzOVAD2BcwVyNCyxK4dlXX89o0VSNwW4PRgoTDbcEPLVYI'
            'lwk80ScEsnAvSyuOFSQPevnwWkGyoM9UyBFrSJREmwKyiAo76wBruOxyCqPJtKhZLNIH9XA+uHtoApUXhdYNULikR0V51+gD'
            'xf9REr8bBmNgD6gf4VqAAKBlgZ3gR8BF3TA4Ca6s/EI5K/GCq4j3eqMhwU+WFXUJ17ChUgEYngygIvBCUnqvwRjqBt6xKsqm'
            'qlXVNIynxl7X5ZLpIAgVTKG9RQAJQA+jpeUBGZhWCikKFimgYBirAEOgZhhIq+QoWOwNUZQkHWELOhGehtehaw3kcR8rgLhN'
            '55uzxpR747tRMEqz06fpR3uv35K9HjJI0+gayaiqNtkGGacfRgDLd3rxPSAF95gsMSpTzVd6vcZFYUwIUQfYbmp4Fuyioohs'
            '1zQcmRXrGWCVpNlkrihkU/T6kRz3ojiEYYAoedWsNkXdaETQGgZskB5tQAgsqiCYWbtpmoi72DZwNjAi0c6XKCXTHOKOAhDW'
            'yRmvBIdrkaXC0EQxAw/irYDlL6LMUwaAMfwoZhRogqzjExbwtLlKn/722c+/XT5Ji9mYiz9999/tbb350cWvz4Pz/a03kZOx'
            'gqbRFSWGMl+vh0Xx2mJ+dHEup9MrUBIF3PQUC+6QrmxZBMNRtLMTTcZMqSYQdbqulisBDqLpKgjMQMmo30tGcYhRJQK4AqeF'
            'Ta/naZoiknXZGFjFEsqCN2N6tMhhkrBeUpiqzPKh4BEykY9dTB6KAk/gY01gjKCBLwWVsaX2UeFzMgmD23fFeHITYq5VWx2F'
            'peQV+vxN4OtNTYTLzlbPfvHgv3909rcFCWkmou1alycXn3z46H+/9cffxRlPHz/B8oRBgNk1WdafTu89ebhz+ow8b3sv3NuP'
            'x8MgDnExizBMx3qzAR6YNF1fXpGnJJGYDJO7RwEQBSE6m9abTY/wVsAp10UJNpynxSZD5qG832gDizSeH0FWUwCRI1BchISg'
            'DhwvAmZHURNiPoIYn9bEVLzYYjWRLMpqo4FLBoE2WBW52ai6Vk2zfT3tLVfkQY4YcAeUSvooa1MVXZOQCNyAGIK1aTZNs1nM'
            'o1glSqieHBRV8fHjn9eyOD44+OLTT//vL3+5tbf3ne98J6jK/uXZrc8+Hp09GU6Ghz/+g93f/ycqCN0mdXnG6pLVNTCFkaTi'
            'CLTi2TO9TpvNpnh+WoJYhmEyHgwS1TgJ623yYrrYTNMN8osgTsE8mJOa0EB8HzBEZD2Lj5B64HTSIa2P+oOGjwD9Ec5BKtEO'
            'ySvvDwtbNwLMJ5dpFlaN1DoaQNL2YJqJuN6tKuiLW0L0nVNd+mAeejwhByQLn6o60CFIhi9SXtsfvf6Hr/2L68UjKhRx+c3Z'
            'Z588+uWjk1/1h+FXP/2r68XSzaYAjuj4+M2I6Uff1N+exluT/T/8o8n3PwBNc6u5yzauLFhdsabGajIgDrSHs8nRAdO7NtsM'
            '1ymtqm4KsIbnaZamy02WwWEsZYS2kuT5B2UuHGMJ9/IyWvq4uKlKgIXrKHJbO24wbEDQn5/r+Rw5C8pdHY0UwCdLOa97YdyX'
            'MXGoy/OxDAMhelKMRyNyHIh5GMgHlOtKHMpbBOk88gmr9Sp8GjosHfSB4vLOZHKYjJdPHqyni2D6+Ov1xZ1ytbvU8uTJ/mj8'
            'fZzQ7393f7989uibk9OBkLfefm/nez8IIcU3KcthnZwBj+sakMy85mAelWEsV5WmyPKsWC3T+WIJu6zyqgKD81UpPGGKXhj0'
            'kzghFwMl4ySriEZhdA5wVYHh0BvEfAFIDQ/5dsRKE1TNkLQRvTngdjC9SJiMsZBW9eI4Vq3WdnheGfMEK9eAK/MQq2SNIh7c'
            'skSP0AK8XZIAEN63vCqkA1MgTxtT/t32XjHcGTx8frV48IvX42BnEk82erxa9I3pGR0k0cH+/qAsH3/4Edvkh2+/ffDDH0W9'
            'AUtTBqVaVfAdV1cWFBF20eRByImmzLN0vZou5lfzdV6kuU9pzFVwhEBxn/T7UTSOENokgcDADJIWxJzWFREKZ1uS12Zkx7Ae'
            'AzDoWgfXMwjOqKl2OANTAFYBkoAcWG4tQ4uwE3zNxTkUcl3FsCmzGwtn1YS6hqiQYryTC157kdpE8rrxnVYc0gHcQvLTW3c3'
            'Wzt92esP9rZAFN7+wQd3fvKT9clJ8eHf1o8e2ryAorn+9OPTLz9vnp/fun188Ae/P7h1wPPCAneqnGNxMH5wM6hNLDXSXJat'
            '0/V6vphezeE7RAQD5XpRX0YKC4pAtnQEe1OwfgWhwdviGWUsT0ARC0FbxeV8GAQ9qr6CSIsh1aWDWGtcxksO4DcHm5870l8w'
            '6QwQDvUvgigUDVEug7QLeBs7q6kwAEIEnul8mr/RE0Bl4jteQzgvuSmuyEZmNv/4/vh6exiKKrOgZ9vbLEmivb1bH3xw9MEH'
            '5Y9/fPnTn1797GdmNU+fn8D+O8d37/3ZP528/SbCyqZLVuQEOnhaw6tC5/l6uVqu1ikUUVWDzvS3R8PdSRyDDIdAFKwezAce'
            '5eApxBuaF8XEqCFSnlNyVSDOAxUmVCSlYmIiZEKFeubVA+HGRdNcGw26EiJUwGAlX+AcEexH8iAiFQFb1Xlm8uXEq2GqHyAt'
            'YlGgaYgHMNWVf7w0l57vEBcwdAPPLGB//NWr7Mz0CpYKF0asP4gmk6DfB+WxTZMMBur+/fpHP0offpM7vVnNIVPv/vN/tvXu'
            'Wy5d2nXKN2sHA1UFoU9ZgEA25BQmiYM4mYAHU0r2Oqx1V7IF6BygczxxebFJ1wtksgLyB8lIHsb9oQp8QQhaATADd/EbAFh2'
            'YzZNfabrv0PIOPtuFB/149FkHJCncITnnlB32iToyxmkkGrdlLmuSojV0kLEU7W3JhvhKRpiDJ4iwi4qusEd558YI4xFNQaT'
            'NevP1/N1Yv8llgrGa4iLgWWe/Pxn/a3xd/71v0Em2jx+rOtGTXb6/eH9P/rjyf37bD5zy6nLMm+dNm0RMEM7qkBixFlmeWOC'
            'upZU/dBGW4BsSVqSUnAbO0jPe5zvstgmsWkTBugMYytnrkCCrOtjpbk5Z2zGqe5zL1I724M/B58KFL4eIs8RNrc+RUdNXgKY'
            'ITlWrDebFIjXlIhdYpgQX0J7PmU95bZU/FfE+8kxsYikrm/qUtzXpgBa1fqL898+m59A7BeTW7GuAbQyigaHh+m3J1/9z/+R'
            'bG1t3747/eyzfLEIdncP3/vg6P33xSa1sM46JcehpN50SR0X9rRiU5anZ9fjrNrGHCCOsJyiU9KYSmNJcFo/TiqeCb4RPCfS'
            '6gZWgIOV0k0VryTf4/JYxa8loYHSEn5XjXf1Yn8lWAQCwEEda2OR4xCe4AxZWdADqIPc5zicRZPs4B7iSZRSZQsmQ4h5x6E8'
            'T5StDS7v4hRiYO62Ppk9+PDkF4v8ep/febJcvbMz5rqIk2TrtTuzh1+vn3/70X/9L/f/5CdYjMVicXj37sEPfoCoMRcnzEMP'
            '10QIISzA0hjVBttqKZGaEtDgCCkdVJfgK+amzk65XTBXClqgfc6OAt4DeQU3DxRkBr7ZZ3ak5JYiAOJSdPse3hxtdYBYNVWk'
            'yftrbxQ6QrdUVOKoKfGZHP8nbgcrSN1WW3zdGjaoOS+RPZ1LnbtGcmg1eVta9jdr5YhP7tZl5frh1edrPYdI/vjLr27d27s3'
            '6sV1KfvJ6Nb++N49a5r15eWzv/kbpUIQrydnZ+effvrB/fs7oB11zQE6iBzwCWQTTAJJ3XZe2pfieHdUD8qCajDg/mLsY2Qf'
            '3k7LTvxIlUVSliGUI4IlDFUU05nMdhstzqcRwgJPrPENOAvCB8oXyK51iSfsAgMRlSBdUvuoBLwjlBryR5ImxoMOzJECgJhb'
            'O3ZlGfIdMG8NomgaL/ZFO2x3Q3ucXwedlgsbVjt727PFdDmfng74xerW7SARkemNhuPbx+UGsFgvTk8Rr+dK/dWDB3o6/bMP'
            'PvgPP/zugQpdhbHR9iP5t9dzVCHzT2TfvV5oE9J73N7oQcIJmjWhZpllq7TOIcAQOiIZjfvb20oBDlyrdq1rnQVk0TtI00Cf'
            '+ZIjOY4mu0Ag+fgi8CDzNQze0QIwg5iERRbWZtaVoIjWnfsUhhSc+fMlWQUIBKqhCJHsC3gmUk8QX5p6VlzwxB6PjhGwPa7v'
            '7vSbEA5UBTKPwqjXH7IgjA6OnYz0JrvS+hkUVln+6vz8jec7f6LkbkOUloq8xBpeWMe2q0EMxRvFdGzLW7JuqizLZtdVUUKp'
            '14ZmCFhJTAoamgyloMFp2p0gQaJrqibDFo7oHbFnRMcNJDO/28N44WxqDJAYz7ljYIbLKJ6X5ayu5sakbSXTmxtZKvDujHEq'
            'pXzCjLvs3sZyF3HWLyvuKOt0udBZPRqNBm+9ZXfi9Wg7S1dDm8qkPxiPB1tbyDvJ7m6T9Nxigav2+30RRf9nMVdx9K8mW3x+'
            '6eGhRQjX3qIrubdczx8wK7CJpiiB9NAaUOulcYVxjRelMBDgo1kue574UU1QU5LGVQ1Vc3yk4AWno22B1u+fwCOmxjwz7lxF'
            'aSA3Wi/h1PAdEaTQyORtoA5UtA0ELgLk45jCrePjncND+OOdO/cUVUTMC958s3FLyGGrSm/ybLaYXc8vj4+Pozg8L9TpR5//'
            '+a1bYcgCJ6Iw3D86vry8QrTzXk8aM6iqLM8fP3483t76TZ7+4PjoVhCqomp9p0U4fkN2vCdRSRo6rK7KcpPm83lZkEuAklDq'
            'tcy05TykfChLcCLQAr/9RDstnv5b3uZvX6YUrct0j8qIB9p9EiankUwFy5umZLRHUpObV5zYKOEfJa9+f7y31x+Px9vbT09O'
            'Xn///XfeeefLL7/c5LkyvsmirQe1HM1DnfOKmrau2p08fHB0dHTy5Kksy+VgdIvUIVaXJXG0vbsznc6RD/tC7DK2F8ewfZ6u'
            'EdK/uZr+JIkG5abbD+4yWBtRRNKpyoq0stlky1mVbZBkKsM6VtKVvnhbxGCUs3zVjioy3UYz68zhrGearmMpRKLxCkTpC8sf'
            'qnADneG6vbQXX2yPRKaF2D46+t4Pf3h5cXF0fIwYv768wjpfn5ytywKo54W73xf1FNOLDNNugUAiDgMe4crX19eT8fDO0e7p'
            'w5OnV1d3DvdjcK00g6f1HBuOhjmJgOZoZ2fvjTcQDnCioNf7dbp+rbf1LnhhpdvE+FLdOS9UG12sVpvpJVQZgIN2QeA7jtcO'
            'gUNDd95NqJwhQdiUldJ667iu5YS3osK9DNxujyK39qE1j4M4o/ozEWESBfAXiNumYa9YChkAMXN6enrx/Ewv1kFhTs+/LdNs'
            '34Yay9HVnXyybHdeiIQbqi0hoPtyMk52tiZbUE6bzfr33roj6qYA5W0qlmXFfIVEGqpgKGSRZaKuk15vMZ/Dde/fvz+fz1fO'
            'PSzr14IoAVcktPUqsPUdS3hcprDOVZnniKa6cxxB1uEeDnwBmOzhA6ptFrGekLzssnAv2P/Nrj7tTLhpox8FwSqOqBHG79b7'
            'DQ/WHru+GSFoF9KYy8vL6dWVLUBKLg5ZdEvZYG87ESFEtbKeJ3lW0SG08SUaMpPmoelP4v3dnb1ev4fPHp88Pzo4vLuzWz4/'
            'YbMrW1kV9cPR2F5fb1s7C4I4irK6Rui+9957nFAje1aX6TiJoKQIMVtkZj6+bLlepdPrAtYBczFULa5BT5jwxVPhXm0haftx'
            'fOGqvcgr3WIejV/Zisb1sYSXxs3C0IFf0lau7brK2jaymxDrekIYW69WI8beVGrC2YRB1cRud3zNWLpolAxbiu86kGaezxsm'
            'DXGjyEYjvrsz3D++oxbzWRRwxOZTu+Dr7J61vd290etvVem6Wa8Hdb0dBIMoinZ3n19cnJ2dlWW5WKXA5K9iORAgRbzb3QGg'
            'gsuuFun1NfmOtt53BOkgwds0xG5arnyRs/3DaUA3/XT8FevcpOnOZEj2c22eMbFWAb9pi2nPEa/8tzUQIHBLiLd6vaFzAXgT'
            'F6fMzZq6eH5aGCO1VaC7ynfG3TipB2lGuy+IMjjRgO+4TaS2JSjbw4fPBKv2t+LJ7u17k51oOFZxXMwXQGgjZch5BA07GOzs'
            '7IDKYEC7e3ury4uHefWegr8KKifQlW2ZbWCdPNsQ6wV5aa3TZegX24hdr+OLFpwu1bb7NfzFZgN7tdWKEdNzV4yfBWFJlVdt'
            'buBG+M6K9thOtcWySoh5GF5oPfftEs5nzLhyu5wdIi+0o2hN03mQDzTXshbBRsnkNff+549/lZW5VIgVc3JZH2xFu/1ovM6D'
            'B98Aw3NbF5L2Am1V6Lra3d0Fb6oqcL2ykepJba+TZBDUlLGAkUVFkbVewVpIVZq68qTfrfLdNy+s8rK5p0OgLpHc9Hm8POEm'
            'tdOErVtpfcHldRDatp7+uwYimub9CDzQaL2YzfKyOCnLPudHjI04GzG3w9kW7RSBf0kVhH5BWMdUrC80+VI9UA0AB1bOJ/Hu'
            'cfw2QmawP6h1fXV58Xw2P3zzzcdZXp2eHjg2VrznMzYy0dXF5c7BwRtvvAEeAf49HI8BSYugdxQ2Mt8guKo8q/LceinkSZiw'
            '3RD4iwm/bDPreky6fTv+8qTfabB64XWNNbl2aaB8DVu2zVTAIE6FC9JTuixZUYTQyfjMmG1nx0JuedMMBetRowiSngu4o/Qu'
            'la8H6c5frCfpxpd4nde2xD8Cwobd+Nj02bPVlwDT8WCC0PjNkyd5VkQ8fFKx1yv7foJbspGx15oKp1goZNNAKULIOD6T8n4Q'
            'JpZBL8FAyLStCGhjyt3A36tmemXuvOslvumDesVS3Hd1+u97CMeKjmgvGhNztIXZKtq6YU0TGp0YOwZ0WrPF7MC5HmcR45Hg'
            'PSH6VMckgAyIhMKpGdKFllLpmkUxDVb7cggpHXLkm40y0hu+8cyogds5FO+kZprqaWHXVWWljo0OmI6unB2IxWGQ74n6ESjx'
            'ZgNaAY+jPGqMkPJZ07zt2LEK4EFNnvuaspdlPrJsS+3Yq73MNGd+01H8clvBdSjEaR+MGjSlT0qSQoZajcBtj2WwKRpwtOuy'
            'BmsHX0OwhDCHdYm1oWP9QA0DrKZNlIy59B2PTnpG1QgO+Vg5XkqZgbuoQGmCRwa8J+7juwp8R4IP2pC7ggOn8TTgbRaXQzaE'
            'oB7kZlPpCl+hPhbDMmYflbJkswSu3VAB6Ouvv16tVltbW70kKYsirZu55MeDAUtXVKj1kqO1hW2jm71wCQ+1omW9bZ8fWZE6'
            'oaUMJI9k21PLQymiQIXKB5Iv1FRaZ2VdNvowL78Lct4QO0U0JVIMwiBWysegG0bhJA43VVkhWNrVoIqH2TCWqbACexKAsChV'
            'qkaUQazqhoZJeE0u5jmHJFUrQQBKGJqbxuucduuAivogGH1ISO0LdaTfuMhd/6RiAaixq4rpbOvoEAbCN+DuyGg5c2fMvR0n'
            'wWTMotDf0rTE/UWvGHcvg0pagzkHQsZxNO4nSRhGtFlKXfneHsI3MUENUWNa5f82oK/GFLXeEBjafcH3knDcIwPmDTi5wCss'
            'fOl17qwoINjDKCy4u2rMWS/SUq1AiKTKZEAFKamwjBBbSgQsiKjzzm9scF367ruYVw3H3Gkn01ALut+v9J1JfkPT20p0EdBq'
            'IitKm+RmD9wzL1fbQsA06/W6Ja9IWFfMrkwzATrs7IJI603GbpoyfU2xa9kMBO0d90AaEAiTUW/Qj8MgoGYmKi4gQgvq38AD'
            'FtF+Z70rI2ra6hLITVtJCGpTajOvECtt+ZUXSA7GUrdyHEZRkBp+7ux1lCAxr6y9JMNBHkD8CaDnzg5l4XW6nk/nSheEAVS6'
            'RAgrGIvD0BbJi9qvpKulsHhDUYOZ79fzNiLhaLrsK7o2qjZJ2yEzteXr2Wz2+uuvf/HFF6DUCPJn357OjbnSut/YYGcPHmfd'
            'hcugkyw1ADnqG4QVYto4DYZKDkbDsNfHrcqyyEG48wqR43UKhR/3vxgQ/iW4PA/DfkAb5/O6mUEn56Xv2GIFeBeyFVyuF9dh'
            'JKKoDoIPG/fUOjXuUR1Wa1/N5LD1ptjADWGdu3fv4fjJJ59s1pv33nmf9kAoi/kUogZMJFT1xgQAcKbqfr7Q/oKBzO+PEDcE'
            'vJCOviHM+cZV3rXGA1AhOPrQYkjwuCV1noUIz9UAAAS9SURBVPZ6IPwZ6AkTd2jjrZbjLUVLP+VwddP6vwKg9JMoSWiJMs2y'
            'dQ7/KEjiE1ZAnTmAiG8ga5cJt8I1NtossiJrDG25MQs7RX4YMlCbKJkJlcWx7Q9OGb+iOwob8hrYVNVULfHKg3VlbEO/1hmP'
            'cbvPPvsMSWZ3e7euGtqXlr2OaRnN4UEy4PWa65VgNXSupK5WEShq7ME0g4C2TYyvi0Lv224Xy2caMhbogx3u7eJGw48++QgG'
            'Qi6D/KB0xvkpZ+/LqMdLMAK5dyBUVE6nVbbxLW/AT6N0LtYFLRmnRAv2Ai/InSv9T0GMr5fURL6p0ozzQ7+5WtM2Dm5tQ+G2'
            'gjCMe1dxchknWdJbOvphBzzUtoNuqHkaYfhSsjrq26+ruqUmSZLANNBJg/7w/Xs/PFC3FUCH+4UBAFL7Z+31jvUlKed9hzZu'
            'pTeNCVTji0W+ibhrQfHqDYP3NVVK3SyYDLaNyWEXRBluvFwufX1ULzBbqRKhqFCNS1J7kqg5N3nWaqXaeu7P2Jmz50zktNUj'
            'NpZafirupQ/tlgf0UwrttmxzYI3yDAG8jrZPhVyFyVlveNXr52FIYzXGqyfTNmbjSL/8Qj7SgXSQh/2I9T01PlNh3otiwAgQ'
            '4s3b73/v9X/84+M/3WF3qKJIm/QIxtp3j2tIcGoKDAfcWGFK31dM2IeYAFiGvuBo7A2z7PrhfUu+obRPBstW5du/dxD3qOkd'
            '1jk/P/f+ZuAOC047Nlb7lvUgiLa3YRNz7XRRtLvFS8u+NuZjJk6RQn0XNfc7dMS5Ldli0I+o3bks9pwNmA1pf5VyeU9IPZg8'
            '3949DyIQLTDSF79zsb4hHQ9q1hT9sN6Okes5RMdkGGzFSVRESytqF9c8NMf3331t8u7be9+b8FuqSUiLWde23RHvoN09zWwj'
            'VCzikQTw6xqhH1jaiYFhwrZW0apG1/ZS4LZWtH3PbTPIZlp/+ekDE5WiU0C+Ed3JwrrPTX2HGtl42/2G2FTDUQKWcH3dFMXc'
            'uF83+u+NnXliQ4Udrw/aShgcAJkxCYJ4k94x1S4zCaf0F5C8FNVgeHnn3jKK8nXW+GY6H1lgIrRpiyMugTgIG+DzQSwHEXQ2'
            'bUFGkeqNw+0kTuIeLi0HyWgc7/T5kGlEFlMvu6ek30413iFqRtDZF8mWNEtpS2VFaJVrfw/RIpbrdi7JPtpSY5vvmqAdCmpo'
            'WRm1zagPjeBc1iCHVCRjF8ZUEf0YkDbHfXcNIC4YjSJjN9fXH6fZX9d6RiKZejDwRfOijuEfZI759LYu7zCLsEJ8KergZU0Q'
            'Lm4dzoaj+WIJvazqvqgSbiSZyTRSliJca1EEtpc02wGDXxCqUk+8x1bacpPJMBgkQa8f9ULMnFHfH53xzn/+T11Jgd1sOXRa'
            '2bf7gga1zSbeNFTNl/zb49tfvvNOGiTtr7QQgLQlJ6nv1/MS2NawYpyEJSQ8OTYMXgNVG3jTurZPjHxXRqwy3fYY/dpE2vH4'
            'Ud38Js3hqEPfxI2bh7CR/0Ff4FxkrYIHNQ3UTQxSolSfxAVTMIMw04ODdO8wXxl2OUnyHof18FW/gRb6UhI0CI5KhLEYUD8w'
            'HgFtztITpuCq4+dtR6sgyOcEle7/Ae6bwYW+x04KAAAAAElFTkSuQmCC'
        ),
    },
}

WHOLE_LABELS = [{'id': 'car_a578bd2790839920',
  'title': 'Dodge Charger SRT Hellcat Redeye Widebody',
  'grade': 'C',
  'brand': 'DODGE',
  'model': 'CHARGER SRT HELLCAT REDEYE WIDEBODY',
  'name_rows': 3,
  'cue': 'hellcat',
  'cue_slips': 0,
  'brand_slips': 1,
  'brand_confidence': 0.7,
  'small_text': None,
  'views': [{'source': {'scan_id': 'b295628bf4a14e9da868fe63f50054f8',
                        'frame_ordinal': 128,
                        'image': 'MA9-evidence\\20261011-05GU-name-recovery-package\\package\\MA9-preview\\debug\\global_garage_raw_evidence\\07e3b115383a4c768c7581533fa5379b\\segment-16\\cdcea846be9a412dad7a66aace3358ac\\frame-008.png',
                        'png_sha256': 'adcd6e99f6cb85dd35097db42e6b61f52b6396dc6ab2a8e0ea5af66b10cd40c7',
                        'card_index': 2,
                        'native_job_id': 100002795,
                        'session_id': 'cdcea846be9a412dad7a66aace3358ac',
                        'card': [692, 225, 399, 198],
                        'page_cache': 'cache/frame-0128.page.json'},
             'reference_roi': [974, 350, 1065, 368],
             'outer_roi': [972, 348, 1067, 370],
             'brand_roi': [972, 338, 1005, 350],
             'row_offsets': [[0, 0, 46, 9], [0, 6, 91, 12]],
             'parts': {},
             'raw_reference_words': ['DOOGE', 'CHARGERSRT', 'HELLCAT REOEYEWIDEBOOY'],
             'scope': 'complete label pixels from independently passed old consumer; not current grade owned or '
                      'native job',
             'pictures': {'core': 'charger_redeye_1_core',
                          'outer': 'charger_redeye_1_outer',
                          'brand': 'charger_redeye_1_brand'}}]},
 {'id': 'car_00bbb8ac1279e6f9',
  'title': 'Formula E Gen 3 EVO Championship Edition',
  'grade': 'A',
  'brand': 'FORMULA E',
  'model': 'GEN 3 EVO CHAMPIONSHIP EDITION',
  'name_rows': 2,
  'cue': 'gen',
  'cue_slips': 1,
  'brand_slips': 0,
  'brand_confidence': 0.9,
  'small_text': {'without': ['2'], 'with': [['evo', 'evg'], ['champ']]},
  'views': [{'source': {'scan_id': 'b295628bf4a14e9da868fe63f50054f8',
                        'frame_ordinal': 355,
                        'image': 'MA9-evidence\\20261011-05GU-name-recovery-package\\package\\MA9-preview\\debug\\global_garage_raw_evidence\\07e3b115383a4c768c7581533fa5379b\\segment-45\\0a5b5257916345909cde55dfa94ed88e\\frame-003.png',
                        'png_sha256': '3d2be407aa0ccd2ab91aff0f6036b5c55209950ccb81fcccd932403214972964',
                        'card_index': 1,
                        'native_job_id': 100006508,
                        'session_id': '0a5b5257916345909cde55dfa94ed88e',
                        'card': [454, 225, 399, 198],
                        'page_cache': 'cache/frame-0355.page.json'},
             'reference_roi': [735, 358, 829, 367],
             'outer_roi': [733, 356, 831, 369],
             'row_offsets': [[0, 0, 94, 9]],
             'parts': {'GEN_3_EVO': [0, 27], 'CHAMPIONSHIP': [27, 70], 'EDITION': [70, 94]},
             'raw_reference_words': ['FORMULA E', 'GEN 3 EVO CHAMFIONSHP EOITION'],
             'scope': 'complete label pixels from independently passed old consumer; not current grade owned or '
                      'native job',
             'pictures': {'core': 'formula_e_gen3_evo_1_core', 'outer': 'formula_e_gen3_evo_1_outer'}},
            {'source': {'scan_id': 'b295628bf4a14e9da868fe63f50054f8',
                        'frame_ordinal': 357,
                        'image': 'MA9-evidence\\20261011-05GU-name-recovery-package\\package\\MA9-preview\\debug\\global_garage_raw_evidence\\07e3b115383a4c768c7581533fa5379b\\segment-45\\0a5b5257916345909cde55dfa94ed88e\\frame-005.png',
                        'png_sha256': '17085f41085160cf020c53800d31415c442a618d72581215a899e2f9e2392017',
                        'card_index': 1,
                        'native_job_id': 100006546,
                        'session_id': '0a5b5257916345909cde55dfa94ed88e',
                        'card': [125, 225, 399, 198],
                        'page_cache': 'cache/frame-0357.page.json'},
             'reference_roi': [406, 358, 500, 368],
             'outer_roi': [404, 356, 502, 370],
             'row_offsets': [[0, 0, 94, 10]],
             'parts': {'GEN_3_EVO': [0, 27], 'CHAMPIONSHIP': [27, 70], 'EDITION': [70, 94]},
             'raw_reference_words': ['FORMULA E', 'GEN 3EW CHAMPIONSHIP EOITON'],
             'scope': 'complete label pixels from independently passed old consumer; not current grade owned or '
                      'native job',
             'pictures': {'core': 'formula_e_gen3_evo_2_core', 'outer': 'formula_e_gen3_evo_2_outer'}}]}]
